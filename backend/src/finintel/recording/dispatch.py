"""根据已提交的封存清单恢复音频任务，重复投递复用相同的媒体和业务键。"""

import asyncio
import hashlib
import json
import subprocess
from fractions import Fraction
from pathlib import Path
from uuid import UUID

from sqlalchemy import ColumnElement, String, and_, cast, func, or_, select

from finintel.ai.providers import ProviderRegistry
from finintel.db.models import MediaHold, MediaSegment, RecordingLease, RecordingRun, Task
from finintel.live_media import seal_audio
from finintel.runtime.service import TaskRuntime, TaskView
from finintel.transcription import AudioSegment
from finintel.transcription.persistence import enqueue_asr

from .audio import decode_spools


def _manifest(folder: Path, run: RecordingRun) -> list[tuple[int, int, str]]:
    count = run.process_info["audio_batches"]
    expected = "manifest.json" if run.state == "RECONNECT_WAIT" else f"rolling-{count:06d}.json"
    if run.process_info.get("manifest") != expected:
        raise ValueError("清单路径不匹配")
    path = folder / expected
    if folder.is_symlink() or path.is_symlink() or path.stat().st_size > 4 * 1024**2:
        raise ValueError("录制清单不可用")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != run.process_info.get("manifest_sha256"):
        raise ValueError("录制清单摘要不符")
    data = json.loads(raw)
    if (data["session"], data["run"], data["fence"]) != (
        str(run.session_id),
        str(run.id),
        run.fence,
    ):
        raise ValueError("录制清单与批次不匹配")
    pieces = [s for s in data["segments"] if s[0].startswith("spool-")]
    if not pieces or (len(pieces) + 4) // 5 != run.process_info["audio_batches"]:
        raise ValueError("录制清单片数不符")
    if run.state != "RECONNECT_WAIT" and len(pieces) % 5:
        raise ValueError("录制中的尾片不得提前发布")
    records = []
    for i, (piece, digest) in enumerate(zip(pieces, data["spool_sha256"], strict=True)):
        name, start, end, size = piece
        if end <= start or name != f"spool-{i:06d}.ts" or (i and pieces[i - 1][2] != start):
            raise ValueError("TS 顺序错误或存在缺口")
        records.append((start, size, digest))
    return records


def _read(folder: Path, offset: int, records: list[tuple[int, int, str]]) -> tuple[bytes, ...]:
    if sum(item[1] for item in records) > 128 * 1024**2:
        raise ValueError("TS 批次超限")
    parts = []
    for index, (_, size, digest) in enumerate(records, offset):
        path = folder / f"spool-{index:06d}.ts"
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise ValueError("封存片不可用")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("封存片摘要不符")
        parts.append(raw)
    return tuple(parts)


def _audio_pts(piece: bytes) -> Fraction:
    # 视频切片以关键帧为界。TS 复用器保留跨片的音频 PTS，不能拿视频边界替代。
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "mpegts",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=start_pts,time_base",
            "-of",
            "json",
            "pipe:0",
        ],
        input=piece,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=True,
    )
    streams = json.loads(result.stdout)["streams"]
    if len(streams) != 1 or "start_pts" not in streams[0]:
        raise ValueError("封存片缺少音频时间戳")
    return Fraction(streams[0]["time_base"]) * int(streams[0]["start_pts"])


def dispatchable() -> ColumnElement[bool]:
    """过期运行须先完成异常对账。正常录制时只消费当前租约下已提交的前缀。"""
    active = (
        select(RecordingLease.id)
        .where(
            RecordingLease.session_id == RecordingRun.session_id,
            RecordingLease.owner_id == cast(RecordingRun.id, String),
            RecordingLease.fence == RecordingRun.fence,
            RecordingLease.expires_at > func.clock_timestamp(),
        )
        .correlate(RecordingRun)
        .exists()
    )
    return and_(
        RecordingRun.process_info["synthetic"].as_boolean().is_(True),
        or_(
            and_(RecordingRun.state == "RECORDING", RecordingRun.ended_at.is_(None), active),
            and_(
                RecordingRun.state.in_(("INTERRUPTED", "RECONNECT_WAIT")),
                RecordingRun.ended_at.is_not(None),
            ),
        ),
    )


async def dispatch_audio(
    runtime: TaskRuntime,
    providers: ProviderRegistry,
    root: Path,
    run_id: UUID,
    *,
    missing_only: bool = False,
) -> list[TaskView]:
    async with runtime.database.session() as db:
        run = await db.scalar(select(RecordingRun).where(RecordingRun.id == run_id, dispatchable()))
        if not run:
            raise ValueError("只处理本地已封存的合成批次")
        previous = await db.scalars(
            select(RecordingRun.process_info).where(
                RecordingRun.session_id == run.session_id,
                RecordingRun.run_no < run.run_no,
                RecordingRun.state.in_(("INTERRUPTED", "RECONNECT_WAIT")),
            )
        )
        first = sum(info["audio_batches"] for info in previous)
        done: dict[int, MediaSegment] = {}
        if missing_only:
            existing = await db.scalars(
                select(MediaSegment)
                .join(MediaHold, MediaHold.artifact_id == MediaSegment.artifact_id)
                .join(Task, Task.id == MediaHold.task_id)
                .where(
                    MediaSegment.run_id == run.id,
                    MediaSegment.track == "audio",
                    MediaHold.reason == "asr",
                    Task.kind == "live_segment.asr",
                )
            )
            done = {piece.sequence_no: piece for piece in existing}

    folder = root / run.id.hex
    records = await asyncio.to_thread(_manifest, folder, run)
    tasks = []
    origin = None
    samples = 0
    previous_end = records[0][0]
    for index in range(0, len(records), 5):
        batch = records[index : index + 5]
        if index // 5 in done:
            prior_piece = done[index // 5]
            samples += int(prior_piece.source_pts["sample_count"])
            previous_end = prior_piece.end_ms
            continue
        parts = await asyncio.to_thread(_read, folder, index, batch)
        pts = await asyncio.to_thread(_audio_pts, parts[0])
        if origin is None:
            if index:
                initial = await asyncio.to_thread(_read, folder, 0, records[:1])
                origin = await asyncio.to_thread(_audio_pts, initial[0])
            else:
                origin = pts
        if abs((pts - origin) * 16000 - samples) > 16:
            raise ValueError("音频 PTS 与累计样本数不连续，需重新核验缺口")
        start = max(previous_end, records[0][0] + round((pts - origin) * 1000))
        sealed = await decode_spools(run.id, index // 5, start, parts, tail=len(parts) < 5)
        samples += sealed.sample_count
        previous_end = sealed.end_ms
        artifact = await seal_audio(runtime.database, root, sealed)
        audio = AudioSegment.from_wav(
            sealed.wav,
            run_id=run.id,
            seq=sealed.seq,
            start_ms=sealed.start_ms,
            sample_count=sealed.sample_count,
        )
        tasks.append(
            await enqueue_asr(
                runtime,
                providers,
                artifact_id=artifact,
                audio=audio,
                sequence_no=first + sealed.seq,
            )
        )
    return tasks
