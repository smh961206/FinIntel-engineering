"""详情页只读取媒体区间、当前引用及任务状态，不加载逐字稿正文。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    LiveSession,
    MediaSegment,
    RecordingRun,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    VersionCitation,
)
from finintel.live_policy import authorized_session
from finintel.task_stages import STAGE_LABELS, task_stage

from .coverage import _duration, _merge, _subtract
from .partial_report import WAIT


class CoverageGap(BaseModel):
    start_ms: int
    end_ms: int


class LiveAnalysisProgress(BaseModel):
    audio_bps: int | None
    transcript_bps: int | None
    correction_bps: int | None
    timeline_bps: int | None
    summary_state: Literal["NONE", "WAITING", "PROCESSING", "FAILED", "READY", "CANCELLED"] = "NONE"
    summary_message: str = "本场尚无可读取的整场总结。"
    task_id: UUID | None = None
    audio_gaps: list[CoverageGap] = []
    audio_gap_count: int = 0
    transcript_gaps: list[CoverageGap] = []
    transcript_gap_count: int = 0
    correction_gaps: list[CoverageGap] = []
    correction_gap_count: int = 0
    timeline_gaps: list[CoverageGap] = []
    timeline_gap_count: int = 0


def _gap_view(
    source: list[tuple[int, int]], covered: list[tuple[int, int]]
) -> tuple[list[CoverageGap], int]:
    missing = _subtract(_merge(source), _merge(covered)) if source else []
    gaps = [CoverageGap(start_ms=start, end_ms=end) for start, end in missing]
    return gaps, len(missing)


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


async def closeout_wait(
    db: AsyncSession, session: UUID, content: UUID, view: LiveAnalysisProgress
) -> None:
    live = await db.get(LiveSession, session)
    if not live or not live.ended_at:
        return
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    if now < live.ended_at + WAIT:
        return
    waiting_kinds = (
        "live_segment.asr",
        "live_segment.correct",
        "transcript.reading_layout",
        "live.analysis",
        "live.summary",
    )
    blocked = (
        await db.execute(
            select(Task.id, Task.kind, Task.control_reason, Task.input_manifest)
            .where(
                Task.content_id == content,
                Task.kind.in_(waiting_kinds),
                (Task.state == "RUNNING")
                & select(TaskAttempt.id)
                .where(
                    TaskAttempt.task_id == Task.id,
                    TaskAttempt.state == "RUNNING",
                    TaskAttempt.lease_expires_at <= now,
                )
                .exists(),
            )
            .order_by(Task.created_at)
            .limit(1)
        )
    ).first()
    if blocked:
        view.task_id = blocked[0]
        view.summary_state = "WAITING"
        label = STAGE_LABELS.get(task_stage(blocked[1], blocked[3]), blocked[1])
        view.summary_message = label + "任务租约已过期，正在等待恢复检查。"
    elif await db.scalar(
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == session,
            RecordingRun.process_info["deferred_archive"].astext.is_not(None),
        )
        .limit(1)
    ):
        view.summary_state = "WAITING"
        view.summary_message = "尾片仍在核验封存，完成后再生成整场总结。"
    elif await db.scalar(
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == session,
            RecordingRun.ended_at.is_not(None),
            RecordingRun.process_info["audio_batches"].as_integer() > 0,
            RecordingRun.process_info["audio_dispatch_complete"].as_boolean().is_not(True),
        )
        .limit(1)
    ):
        view.summary_state = "WAITING"
        view.summary_message = "关场后音频仍在登记或核验，完成后再生成整场总结。"
    elif not view.task_id:
        view.summary_message = "已超过关场等待时间，正在等待直播转写、逐字稿校对和语义分段收尾。"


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
    audio_gaps, audio_gap_count = _gap_view([(0, duration)] if duration else [], tracks[0])
    transcript_gaps, transcript_gap_count = _gap_view(tracks[0], tracks[1])
    correction_gaps, correction_gap_count = _gap_view(tracks[1], tracks[2])
    timeline_gaps, timeline_gap_count = _gap_view(tracks[2], tracks[3])
    view = LiveAnalysisProgress(
        audio_bps=audio,
        transcript_bps=transcript,
        correction_bps=correction,
        timeline_bps=topics,
        audio_gaps=audio_gaps,
        audio_gap_count=audio_gap_count,
        transcript_gaps=transcript_gaps,
        transcript_gap_count=transcript_gap_count,
        correction_gaps=correction_gaps,
        correction_gap_count=correction_gap_count,
        timeline_gaps=timeline_gaps,
        timeline_gap_count=timeline_gap_count,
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
            view.summary_message = (
                "整场总结已生成，覆盖范围见缺失说明。"
                if latest[1] == "PARTIAL_SUCCESS"
                else "整场总结已生成。"
            )
    elif await authorized_session(db, content, "summary") == session:
        view.summary_state = "WAITING"
        view.summary_message = (
            f"关场后至少等待 {int(WAIT.total_seconds())} 秒，待尾段处理完成后自动生成总结。"
        )
    if view.summary_state in ("WAITING", "PROCESSING"):
        await closeout_wait(db, session, content, view)
    return view
