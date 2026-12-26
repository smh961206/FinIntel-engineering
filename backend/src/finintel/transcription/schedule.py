"""只为显式注入、且与已发布合成原稿匹配的样本补投校对任务。"""

import logging
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Content,
    LiveSession,
    MediaSegment,
    RecordingRun,
    SourceAnchor,
    Task,
    TranscriptSegment,
)
from finintel.recording.retirement import recording_files_retired
from finintel.runtime.service import TaskRuntime

from .correction import Correction, _snapshot, correction_draft
from .review import _fake_tasks

logger = logging.getLogger(__name__)


class CorrectionSample(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    session_id: UUID
    correction: Correction


async def _match(db: AsyncSession, sample: CorrectionSample) -> UUID | None:
    spec = sample.correction
    outputs = spec.output.get("segments")
    if (
        not isinstance(outputs, list)
        or len(outputs) != 1
        or not isinstance(outputs[0], dict)
        or outputs[0].get("segment_ref") != str(spec.segment_id)
    ):
        return None
    content = await db.scalar(
        select(Content.id)
        .join(LiveSession, LiveSession.content_id == Content.id)
        .join(RecordingRun, RecordingRun.session_id == LiveSession.id)
        .join(MediaSegment, MediaSegment.run_id == RecordingRun.id)
        .join(SourceAnchor, SourceAnchor.media_segment_id == MediaSegment.id)
        .join(TranscriptSegment, TranscriptSegment.artifact_id == MediaSegment.artifact_id)
        .where(
            TranscriptSegment.id == spec.segment_id,
            LiveSession.id == sample.session_id,
            Content.kind == "live",
            Content.archived_at.is_(None),
            Content.merged_into_id.is_(None),
            RecordingRun.process_info.contains({"synthetic": True}),
            ~recording_files_retired(),
            MediaSegment.track == "audio",
            SourceAnchor.id == spec.anchor_id,
            SourceAnchor.artifact_id == MediaSegment.artifact_id,
            SourceAnchor.start_ms == MediaSegment.start_ms,
            SourceAnchor.end_ms == MediaSegment.end_ms,
        )
    )
    if not content:
        return None
    try:
        line, raw, _, _ = await _snapshot(db, content, spec, lock=False)
    except ValueError:
        # 已完成首轮校对、原稿过期或用户另存版本时，旧样本自然失配。
        return None
    if not line.artifact_id or raw.payload.get("simulated") is not True:
        return None
    published = await db.scalar(
        _fake_tasks()
        .with_only_columns(Task.id)
        .where(
            Task.state == "SUCCESS",
            Task.content_id == content,
            Task.input_manifest["semantic_inputs"]["artifact_id"].as_string()
            == str(line.artifact_id),
            Task.result_manifest.contains(
                {
                    "simulated": True,
                    "segment_id": str(line.id),
                    "raw_version_id": str(raw.id),
                    "anchor_id": str(spec.anchor_id),
                }
            ),
        )
    )
    return content if published else None


async def scan_corrections(runtime: TaskRuntime, samples: tuple[CorrectionSample, ...]) -> None:
    """每轮同一分片最多选择一个匹配样本，跨轮由 Task 幂等键去重。"""
    if len(samples) > 32:
        raise ValueError("单次最多检查 32 个校对样本")
    scheduled: set[UUID] = set()
    for sample in samples:
        spec = sample.correction
        if spec.segment_id in scheduled:
            continue
        try:
            async with runtime.database.session() as db:
                content = await _match(db, sample)
            if content:
                await runtime.create_task(correction_draft(content, spec))
                scheduled.add(spec.segment_id)
        except Exception as exc:
            logger.warning(
                "校对样本待核查 segment=%s error=%s", spec.segment_id, type(exc).__name__
            )
