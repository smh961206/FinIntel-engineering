"""已核听的尾音补记单独留档。只核实来源，不改变转写覆盖或派发任务。"""

import hashlib
import json
from typing import Annotated
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    RecordingGap,
    RecordingRun,
)

SCHEMA = "recording-tail-note-v1"
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class TailNote(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: UUID
    run_id: UUID
    fence: int = Field(gt=0)
    manifest: Digest
    audio_hash: Digest
    video_hash: Digest
    wave_hash: Digest
    seq: int = Field(gt=0)
    packets: int = Field(gt=0)
    offset: int = Field(ge=0)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    video_end_ms: int = Field(gt=0)

    def digest(self, body: str) -> str:
        data = json.dumps([SCHEMA, self.model_dump(mode="json"), body], sort_keys=True)
        return hashlib.sha256(data.encode()).hexdigest()


async def reviewed_tail(
    db: AsyncSession, session: UUID, run: UUID, audio_end: int, video_end: int
) -> str | None:
    """只接受当前场次、同一运行和同一接头的已核听笔记。通知只返回脱敏结论。"""
    row = (
        await db.execute(
            select(
                DocumentVersion.payload,
                DocumentVersion.body,
                DocumentVersion.input_hash,
                RecordingRun.fence,
                RecordingRun.process_info["manifest_sha256"].astext,
            )
            .select_from(Document)
            .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
            .join(LiveSession, LiveSession.content_id == Document.content_id)
            .join(RecordingRun, RecordingRun.session_id == LiveSession.id)
            .where(
                Document.id == uuid5(run, SCHEMA),
                Document.kind == "note",
                Document.state == "active",
                DocumentVersion.schema_version == SCHEMA,
                LiveSession.id == session,
                RecordingRun.id == run,
                ~select(RecordingGap.id)
                .where(
                    RecordingGap.session_id == session,
                    RecordingGap.start_ms < video_end,
                    (RecordingGap.end_ms.is_(None) | (RecordingGap.end_ms > audio_end)),
                )
                .exists(),
            )
        )
    ).one_or_none()
    if row is None:
        return None
    payload, body, digest, fence, manifest = row
    try:
        note = TailNote.model_validate_json(json.dumps(payload))
    except ValidationError:
        return None
    if (
        not body.strip()
        or note.digest(body) != digest
        or (note.session_id, note.run_id, note.fence, note.manifest)
        != (session, run, fence, manifest)
        or (note.start_ms, note.video_end_ms) != (audio_end, video_end)
        or not 0 < note.end_ms - audio_end <= 60_000
        or not 0 <= video_end - note.end_ms < 1000
    ):
        return None
    # 对照清单以外的存储登记，避免同长度替换或已退役媒体沿用旧结论。
    sources = await db.execute(
        select(MediaSegment.track, MediaBlob.sha256)
        .select_from(MediaSegment)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .join(LiveSession, LiveSession.content_id == MediaArtifact.content_id)
        .where(
            LiveSession.id == session,
            MediaSegment.run_id == run,
            MediaArtifact.kind == MediaSegment.track,
            MediaArtifact.part_no == 1,
            MediaArtifact.released_at.is_(None),
            MediaBlob.state == "ready",
            MediaBlob.deleted_at.is_(None),
            (
                (MediaSegment.track == "audio")
                & (MediaSegment.sequence_no == note.seq - 1)
                & (MediaSegment.end_ms == audio_end)
            )
            | ((MediaSegment.track == "video") & (MediaSegment.end_ms == video_end)),
        )
    )
    if sorted((track, sha) for track, sha in sources) != [
        ("audio", note.audio_hash),
        ("video", note.video_hash),
    ]:
        return None
    return (
        f"已核听并单独补记 {(note.end_ms - audio_end) / 1000:.3f} 秒尾音。"
        f"末端 {video_end - note.end_ms} 毫秒未核实。原转写和总结保留。"
    )
