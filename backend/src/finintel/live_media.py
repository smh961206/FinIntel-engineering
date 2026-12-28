"""封存的录制音频按内容寻址，先落盘，再以短事务登记会话映射。"""

import asyncio
import hashlib
import os
import tempfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, MediaArtifact, MediaBlob, MediaSegment
from finintel.db.session import Database
from finintel.recording.audio import AudioSegment
from finintel.recording.retirement import lock_retained_run, recording_is_retired
from finintel.transcription import AudioSegment as ASRInput


def _persist(root: Path, relative: Path, data: bytes, digest: str) -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not target.parent.resolve().is_relative_to(root.resolve()) or target.is_symlink():
        raise ValueError("音频路径越界")
    with tempfile.NamedTemporaryFile(dir=target.parent) as staging:
        staging.write(data)
        staging.flush()
        os.fsync(staging.fileno())
        try:
            os.link(staging.name, target)
        except FileExistsError:
            if (
                target.stat().st_size != len(data)
                or hashlib.sha256(target.read_bytes()).hexdigest() != digest
            ):
                raise ValueError("封存文件与摘要不符") from None
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


async def seal_audio(
    database: Database,
    root: Path,
    audio: AudioSegment,
    *,
    packet_start: Fraction | None = None,
    packet_end: Fraction | None = None,
    speech_plan: dict[str, object] | None = None,
    review_guard: Callable[[AsyncSession], Awaitable[None]] | None = None,
) -> UUID:
    info = ASRInput.from_wav(
        audio.wav,
        run_id=audio.run_id,
        seq=audio.seq,
        start_ms=audio.start_ms,
        sample_count=audio.sample_count,
    )
    relative = Path("audio", info.sha256[:2], info.sha256 + ".wav")
    # 解码期间可能已提交历史删除。落盘不持锁，登记时再与删除串行。
    async with database.session() as db:
        if await recording_is_retired(db, audio.run_id):
            raise ValueError("录制已列入删除计划，停止登记音频")
    await asyncio.to_thread(_persist, root, relative, audio.wav, info.sha256)
    async with database.session() as db, db.begin():
        run = await lock_retained_run(db, audio.run_id)
        if not run or run.state == "FAILED":
            raise ValueError("录制批次不存在或已失败、已列入删除计划")
        if review_guard:
            await review_guard(db)
        live = await db.get(LiveSession, run.session_id)
        if live is None:
            raise ValueError("缺少录制场次")
        existing = (
            await db.execute(
                select(MediaSegment, MediaArtifact, MediaBlob)
                .join(MediaArtifact, MediaSegment.artifact_id == MediaArtifact.id)
                .join(MediaBlob, MediaArtifact.blob_id == MediaBlob.id)
                .where(
                    MediaSegment.run_id == run.id,
                    MediaSegment.track == "audio",
                    MediaSegment.sequence_no == audio.seq,
                )
            )
        ).one_or_none()
        if existing:
            segment, artifact, blob = existing
            if (
                segment.start_ms != audio.start_ms
                or segment.end_ms != audio.end_ms
                or blob.sha256 != info.sha256
                or artifact.released_at
                or blob.state != "ready"
            ):
                raise ValueError("音频分片冲突或已释放")
            if segment.source_pts.get("speech") != speech_plan:
                raise ValueError("音频切分计划冲突")
            # 旧片不补写首包证据。已有证据在恢复时不可改变。
            first = segment.source_pts.get("audio_packet_start")
            if packet_start is not None and first is not None and first != str(packet_start):
                raise ValueError("封存音频包起点冲突")
            if packet_end is not None:
                old = segment.source_pts.get("audio_packet_end")
                if old is not None and old != str(packet_end):
                    raise ValueError("封存音频包终点冲突")
                if old is None:
                    segment.source_pts = {**segment.source_pts, "audio_packet_end": str(packet_end)}
            return artifact.id
        await db.execute(
            insert(MediaBlob)
            .values(
                sha256=info.sha256,
                relative_path=str(relative),
                size_bytes=len(audio.wav),
                mime_type="audio/wav",
                state="ready",
                sealed_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing()
        )
        ready = await db.scalar(
            select(MediaBlob)
            .where(
                MediaBlob.sha256 == info.sha256,
                MediaBlob.state == "ready",
                MediaBlob.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if not ready or ready.size_bytes != len(audio.wav) or ready.relative_path != str(relative):
            raise ValueError("同摘要文件不可用或路径冲突")
        output = MediaArtifact(
            content_id=live.content_id,
            blob_id=ready.id,
            kind="audio",
            part_no=1,
            duration_ms=audio.end_ms - audio.start_ms,
            retention_class="seven_days",
        )
        db.add(output)
        await db.flush()
        db.add(
            MediaSegment(
                run_id=run.id,
                artifact_id=output.id,
                track="audio",
                sequence_no=audio.seq,
                start_ms=audio.start_ms,
                end_ms=audio.end_ms,
                precision="SEGMENT",
                source_pts={
                    "sample_count": audio.sample_count,
                    "sample_rate": 16000,
                    **({"speech": speech_plan} if speech_plan else {}),
                    **(
                        {"audio_packet_start": str(packet_start)}
                        if packet_start is not None
                        else {}
                    ),
                    **({"audio_packet_end": str(packet_end)} if packet_end is not None else {}),
                },
            )
        )
        return output.id
