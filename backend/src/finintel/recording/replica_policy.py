"""关场副本操作的发布边界。当前没有真实核验或回收许可。"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    PlatformAccount,
    RecordingRun,
    SourceAnchor,
    Task,
    TranscriptSegment,
)
from finintel.history import visible
from finintel.runtime.models import LivePayload


@dataclass(frozen=True)
class Release:
    """由独立审核的发布版本固定。没有环境变量、数据库标志或请求参数可打开。"""

    since: datetime
    workspace: Path
    approval: str
    m102_passed: bool = False
    reclaim: bool = False

    def require(self, closed: datetime | None, *, write: bool) -> None:
        if (
            self is not APPROVED
            or not self.approval.strip()
            or self.since.tzinfo is None
            or closed is None
            or closed < self.since
            or (write and (self.reclaim is not True or self.m102_passed is not True))
        ):
            raise PermissionError("未获本次关场的副本操作许可")


# 只能在完成审核的后续发布中替换。关场巡检与已有封装不受此开关影响。
APPROVED: Release | None = None


def require_batches(run: RecordingRun, segments: list[MediaSegment]) -> None:
    """按已冻结的切点逐批核对。跳过整批、多切少一片或挪用邻片都不能放行。"""
    info = run.process_info
    review = info.get("audio_review_v1")
    count = info.get("audio_batches")
    if (
        type(count) is not int
        or count <= 0
        or not isinstance(review, dict)
        or review.get("state") not in ("CHECKED", "APPENDED")
        or review.get("skipped") != []
        or info.get("audio_unverified_batches", []) != []
        or not segments
        or review.get("audio_end_ms") != segments[-1].end_ms
    ):
        raise ValueError("缺少完整的音频派发或尾音凭据")
    batch = index = 0
    points: list[int] = []
    appended = review["state"] == "APPENDED"
    for seq, part in enumerate(segments):
        meta = part.source_pts
        if not isinstance(meta, dict):
            raise ValueError("缺少音频样本凭据")
        plan = meta.get("speech")
        samples = meta.get("sample_count")
        tail = appended and seq == len(segments) - 1
        if (
            part.sequence_no != seq
            or meta.get("sample_rate") != 16000
            or type(samples) is not int
            or samples <= 0
            or (samples + 15) // 16 != part.end_ms - part.start_ms
            or not isinstance(plan, dict)
            or "excluded_spool" in plan
            or type(plan.get("batch")) is not int
            or plan["batch"] != (-1 if tail else batch)
            or type(plan.get("index")) is not int
            or plan["index"] != index
        ):
            raise ValueError("音频批次、次序或样本长度不符")
        if tail and (
            batch != count
            or index != 0
            or not isinstance(review.get("archive"), dict)
            or plan.get("archive") != review["archive"]
            or plan["archive"].get("manifest") != info["manifest_sha256"]
        ):
            raise ValueError("补尾来源与已封存录像不符")
        if not index:
            points = plan.get("points", [])
            if (
                not isinstance(points, list)
                or not 2 <= len(points) <= 8
                or any(type(n) is not int for n in points)
                or points[0] != 0
            ):
                raise ValueError("音频切点不合法")
        if plan.get("points") != points or points[index + 1] - points[index] != samples:
            raise ValueError("切点和原始音频样本不一致")
        index += 1
        if index + 1 == len(points):
            batch += 1
            index = 0
    if index or batch != count + int(appended):
        raise ValueError("封存的音频批次未完整登记")


async def require_publication(
    db: AsyncSession, live: LiveSession, runs: list[RecordingRun]
) -> None:
    """每个音频片都须有与该片、时间、原稿和来源一致的已释放任务。"""
    if not await db.scalar(
        select(PlatformAccount.id)
        .join(LiveSession, LiveSession.account_id == PlatformAccount.id)
        .where(
            LiveSession.id == live.id,
            PlatformAccount.id == live.account_id,
            PlatformAccount.creator_id == live.creator_id,
            PlatformAccount.platform.in_(("douyin", "bilibili")),
            visible("live", LiveSession.id),
        )
    ):
        raise ValueError("场次不可见或账号归属异常")
    from .archive_check import closed_events

    events, additions = await closed_events(db, live.id, runs)
    if (
        len(events) != 1
        or events[0]
        != LivePayload(
            session_id=live.id,
            session_state="CLOSED",
            recording_state="STOPPED",
            recorded_ms=runs[-1].process_info["last_end_ms"],
        )
        or any(
            additions[str(r.id)]["added_ms"]
            != r.process_info["last_end_ms"] - r.process_info["start_ms"]
            for r in runs
            if str(r.id) in additions
        )
    ):
        raise ValueError("下播事件或补登记与实录时长不一致")

    line = TranscriptSegment
    version = DocumentVersion
    audio = (
        select(MediaSegment.id)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .where(RecordingRun.session_id == live.id, MediaSegment.track == "audio")
    )
    spec = Task.input_manifest["semantic_inputs"]
    published = (
        audio.join(MediaHold, MediaHold.artifact_id == MediaArtifact.id)
        .join(Task, Task.id == MediaHold.task_id)
        .join(line, line.artifact_id == MediaArtifact.id)
        .join(Document, Document.id == line.raw_document_id)
        .join(version, version.id == Document.current_version_id)
        .join(SourceAnchor, SourceAnchor.source_version_id == version.id)
        .where(
            MediaHold.reason == "asr",
            MediaHold.released_at.is_not(None),
            Task.kind == "live_segment.asr",
            Task.state == "SUCCESS",
            Task.content_id == live.content_id,
            spec["artifact_id"].astext == cast(MediaArtifact.id, Text),
            spec["sequence_no"].astext == cast(line.sequence_no, Text),
            spec["audio"]["sha256"].astext == MediaBlob.sha256,
            spec["audio"]["start_ms"].astext == cast(line.start_ms, Text),
            spec["audio"]["run_id"].astext == cast(MediaSegment.run_id, Text),
            spec["audio"]["seq"].astext == cast(MediaSegment.sequence_no, Text),
            spec["audio"]["sample_count"] == MediaSegment.source_pts["sample_count"],
            line.part_no == 1,
            line.content_id == live.content_id,
            line.start_ms == MediaSegment.start_ms,
            line.end_ms == MediaSegment.end_ms,
            Document.kind == "raw_asr",
            Document.content_id == live.content_id,
            version.document_id == Document.id,
            version.origin == "source",
            version.input_hash == MediaBlob.sha256,
            SourceAnchor.artifact_id == MediaArtifact.id,
            SourceAnchor.media_segment_id == MediaSegment.id,
            SourceAnchor.start_ms == line.start_ms,
            SourceAnchor.end_ms == line.end_ms,
        )
    )
    if await db.scalar(select(audio.except_(published).exists())):
        raise ValueError("原始转写或媒体引用未完整落库")
