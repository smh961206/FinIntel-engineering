"""详情页只读取媒体区间、当前引用及任务状态，不加载逐字稿正文。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    MediaSegment,
    RecordingRun,
    SourceAnchor,
    Task,
    TranscriptSegment,
    VersionCitation,
)
from finintel.live_policy import authorized_session

from .coverage import _duration, _merge
from .partial_report import WAIT


class LiveAnalysisProgress(BaseModel):
    audio_bps: int | None
    transcript_bps: int | None
    correction_bps: int | None
    timeline_bps: int | None
    summary_state: Literal["NONE", "WAITING", "PROCESSING", "FAILED", "READY", "CANCELLED"] = "NONE"
    summary_message: str = "本场尚无可读取的整场总结。"
    task_id: UUID | None = None


def summary_status(
    view: LiveAnalysisProgress, state: str, reason: str | None, code: str | None
) -> None:
    if state == "FAILED":
        view.summary_state = "FAILED"
        view.summary_message = {
            "SUMMARY_TRUNCATED": "总结输出达到上限，费用核实且可拆分时自动续算。",
            "ANALYSIS_FAILED": "模型分析失败，请查看任务记录并核对费用。",
            "PUBLICATION_FAILED": "总结发布失败，请核对输入版本和引用。",
            "INVALID_ANALYSIS": "输入或引用校验未通过，未发布总结。",
        }.get(reason or "", "总结处理失败，请查看任务记录。")
    elif state == "CANCELLED":
        view.summary_state = "CANCELLED"
        view.summary_message = "总结任务已取消。"
    elif state in ("WAITING_AUTH", "WAITING_BUDGET", "RETRY_WAITING", "WAITING_DEPENDENCY"):
        view.summary_state = "WAITING"
        view.summary_message = {
            "WAITING_AUTH": "等待服务授权。",
            "WAITING_BUDGET": "等待可用预算。",
            "RETRY_WAITING": "等待任务重试。",
        }.get(state, "等待前序任务完成。")
    else:
        view.summary_state = "PROCESSING"
        view.summary_message = (
            "正在重建整场主题…" if code == "PT-004" else "正在生成分章和整场总结…"
        )


async def read_progress(db: AsyncSession, session: UUID, content: UUID) -> LiveAnalysisProgress:
    timeline = select(Document.current_version_id).where(
        Document.content_id == content, Document.kind == "timeline", Document.state == "active"
    )
    cited = select(VersionCitation.anchor_id).where(VersionCitation.version_id.in_(timeline))
    s = TranscriptSegment
    q = (
        select(
            MediaSegment.start_ms,
            MediaSegment.end_ms,
            MediaSegment.track,
            s.id,
            s.corrected_document_id,
            SourceAnchor.id.in_(cited),
        )
        .select_from(MediaSegment)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .outerjoin(
            s,
            (s.artifact_id == MediaSegment.artifact_id)
            & (s.content_id == content)
            & (s.start_ms == MediaSegment.start_ms)
            & (s.end_ms == MediaSegment.end_ms),
        )
        .outerjoin(Document, Document.id == s.raw_document_id)
        .outerjoin(
            SourceAnchor,
            (SourceAnchor.source_version_id == Document.current_version_id)
            & (SourceAnchor.media_segment_id == MediaSegment.id),
        )
        .where(RecordingRun.session_id == session)
    )
    tracks: list[list[tuple[int, int]]] = [[], [], [], []]
    duration = 0
    for start, end, track, raw, corrected, topic in await db.execute(q):
        duration = max(duration, end)
        if track == "audio" and 0 <= start < end:
            for spans, include in zip(tracks, (True, raw, corrected, topic), strict=True):
                if include:
                    spans.append((start, end))
    audio, transcript, correction, topics = [
        _duration(_merge(spans)) * 10000 // duration if duration else None for spans in tracks
    ]
    view = LiveAnalysisProgress(
        audio_bps=audio, transcript_bps=transcript, correction_bps=correction, timeline_bps=topics
    )
    latest = (
        await db.execute(
            select(
                Task.id,
                Task.state,
                Task.control_reason,
                Task.input_manifest["semantic_inputs"]["code"].astext,
            )
            .where(Task.content_id == content, Task.kind == "live.summary")
            .order_by(Task.created_at.desc(), Task.id.desc())
            .limit(1)
        )
    ).first()
    if latest:
        view.task_id = latest[0]
        summary_status(view, latest[1], latest[2], latest[3])
        if latest[1] in ("SUCCESS", "PARTIAL_SUCCESS") and await db.scalar(
            select(Document.id).where(
                Document.content_id == content,
                Document.kind == "report",
                Document.state == "active",
                Document.current_version_id.is_not(None),
            )
        ):
            view.summary_state = "READY"
            view.summary_message = "整场总结已生成。"
    elif await authorized_session(db, content, "summary") == session:
        view.summary_state = "WAITING"
        view.summary_message = (
            f"关场后至少等待 {int(WAIT.total_seconds())} 秒，待尾段处理完成后自动生成总结。"
        )
    return view
