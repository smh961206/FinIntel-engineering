"""根据已提交的封存清单恢复音频任务，重复投递复用相同的媒体和业务键。"""

import asyncio
import hashlib
import json
import logging
import os
import stat
import subprocess
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from uuid import UUID

from sqlalchemy import ColumnElement, String, and_, cast, func, or_, select

from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.models import ProviderCapability
from finintel.ai.providers import ProviderRegistry
from finintel.db.models import (
    MediaHold,
    MediaSegment,
    RecordingLease,
    RecordingRun,
    Task,
)
from finintel.live_media import seal_audio
from finintel.runtime.service import TaskRuntime, TaskView
from finintel.transcription import AudioSegment
from finintel.transcription.persistence import enqueue_asr

from .audio import decode_spools
from .audio_boundary import AudioBoundary, measure_boundary, sealed_audio
from .audio_status import audio_dispatch_confirmed as audio_dispatch_confirmed
from .diagnostics import _folder
from .retirement import lock_retained_run, recording_files_retired
from .speech import VERSION, divide, pauses, speech_edges, split_points


def _sealed_bytes(folder: Path, name: str, limit: int) -> bytes:
    with _folder(folder) as directory:
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
                raise ValueError("封存文件类型或大小不符")
            return stream.read(limit + 1)


def _manifest(
    folder: Path, run: RecordingRun, *, real: bool = False
) -> list[tuple[int, int, int, str]]:
    count = run.process_info["audio_batches"]
    if type(count) is not int or count <= 0:
        raise ValueError("封存批次数量无效")
    final = run.state == "RECONNECT_WAIT" or (
        real and run.ended_at is not None and run.process_info.get("manifest") == "manifest.json"
    )
    expected = "manifest.json" if final else f"rolling-{count:06d}.json"
    if run.process_info.get("manifest") != expected:
        raise ValueError("清单路径不匹配")
    raw = _sealed_bytes(folder, expected, 4 * 1024**2)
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
    if not final and len(pieces) % 5:
        raise ValueError("录制中的尾片不得提前发布")
    records = []
    for i, (piece, digest) in enumerate(zip(pieces, data["spool_sha256"], strict=True)):
        name, start, end, size = piece
        if (
            type(start) is not int
            or type(end) is not int
            or type(size) is not int
            or start < 0
            or end <= start
            or size <= 0
            or name != f"spool-{i:06d}.ts"
            or (i and (pieces[i - 1][2] > start or (not real and pieces[i - 1][2] != start)))
        ):
            raise ValueError("TS 顺序错误或存在缺口")
        records.append((start, end, size, digest))
    return records


def _read(folder: Path, offset: int, records: list[tuple[int, int, int, str]]) -> tuple[bytes, ...]:
    if sum(item[2] for item in records) > 128 * 1024**2:
        raise ValueError("TS 批次超限")
    parts = []
    for index, (_, _, size, digest) in enumerate(records, offset):
        raw = _sealed_bytes(folder, f"spool-{index:06d}.ts", size)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("封存片摘要不符")
        parts.append(raw)
    return tuple(parts)


def _batches(records: list[tuple[int, int, int, str]]) -> list[tuple[int, int]]:
    """固定五片窗口内按已公布缺口拆批，滚动清单增长不改变先前的分批。"""
    batches = []
    for start in range(0, len(records), 5):
        end = min(start + 5, len(records))
        left = start
        for index in range(start + 1, end):
            if records[index - 1][1] != records[index][0]:
                batches.append((left, index))
                left = index
        batches.append((left, end))
    return batches


def _boundary(
    folder: Path, records: list[tuple[int, int, int, str]], digest: str, samples: int, pieces: int
) -> AudioBoundary | None:
    """仅在首次关场确认前读已核验的首尾片。独立核验失败时保留原缺口。"""
    try:
        first = _read(folder, 0, records[:1])[0]
        last = first if len(records) == 1 else _read(folder, len(records) - 1, records[-1:])[0]
        return measure_boundary(first, last, digest, samples, pieces)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        logging.getLogger(__name__).warning("音视频时钟未能核验 type=%s", type(exc).__name__)
        return None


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


@dataclass(frozen=True)
class PacketClock:
    first: Fraction
    pcm_span: Fraction
    end: Fraction
    boundary: int | None = None
    jump: Fraction = Fraction(0)
    cut_ms: int = 0
    first_hash: str = ""
    last_hash: str = ""
    sample_rate: int = 0
    codec_name: str = ""
    time_base: Fraction = Fraction(0)


def _audio_span(parts: tuple[bytes, ...]) -> tuple[Fraction, Fraction, Fraction]:
    clock = _packet_clock(parts)
    return clock.first, clock.pcm_span, clock.end


def _packet_clock(parts: tuple[bytes, ...]) -> PacketClock:
    """逐包复核待识别的真实音轨，不能把片内丢帧压缩成连续文字时间。"""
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
            "-show_packets",
            "-show_data_hash",
            "sha256",
            "-show_entries",
            "packet=pts,duration,flags,data_hash:stream=time_base,codec_name,sample_rate",
            "-of",
            "json",
            "pipe:0",
        ],
        input=b"".join(parts),
        capture_output=True,
        timeout=10,
        check=True,
    )
    if result.stderr:
        raise ValueError("真实音轨读取异常")
    data = json.loads(result.stdout)
    if len(data["streams"]) != 1 or not data["packets"]:
        raise ValueError("真实音轨缺少可核验时间")
    time_base = Fraction(data["streams"][0]["time_base"])
    packets = data["packets"]
    if any("pts" not in packet or "duration" not in packet for packet in packets):
        raise ValueError("真实音轨缺少可核验时间")
    first = Fraction(packets[0]["pts"]) * time_base
    previous = None
    duration = Fraction(0)
    tolerance = Fraction(5, 1000)
    jump = Fraction(0)
    boundary = None
    stream = data["streams"][0]
    for index, packet in enumerate(packets):
        pts = Fraction(packet["pts"]) * time_base
        length = Fraction(packet["duration"]) * time_base
        if "C" in packet.get("flags", "") or not 0 < length <= 1:
            raise ValueError("真实音轨存在坏包或无效时长")
        if previous is not None and abs(pts - previous) > tolerance:
            # 仅处理单处、严格递增的 AAC 时间戳异常。不同包不可按重叠去重。
            prior = packets[index - 1]
            rate = int(stream.get("sample_rate", 0))
            if (
                boundary is not None
                or stream.get("codec_name") != "aac"
                or rate not in (44100, 48000)
                or time_base != Fraction(1, 90000)
                or pts <= Fraction(prior["pts"]) * time_base
                or not packet.get("data_hash")
                or not prior.get("data_hash")
                or packet["data_hash"] == prior["data_hash"]
                or any(
                    abs(Fraction(row["duration"]) * time_base - Fraction(1024, rate)) > time_base
                    for row in packets
                )
            ):
                raise ValueError("真实音轨存在未解析的包边界或缺口")
            jump = pts - previous
            boundary = index
        previous = pts + length
        duration += length
    assert previous is not None
    # MPEG-TS 将 AAC 44.1 kHz 的每包时长截为 2089 个时钟刻度，
    # 相加会累积舍入误差。首尾 PTS 只需使用一次末包时长。
    span = previous - first - jump
    if abs(span - duration) > max(tolerance, len(data["packets"]) * time_base):
        raise ValueError("真实音轨累计时间偏差超限")
    cut_ms = 0
    if boundary is not None:
        frame = Fraction(1024, int(stream["sample_rate"]))
        # 前后两段均须独立匹配采样时钟，避免两个方向的误差互相抵消。
        cut_ms = round(frame * boundary * 1000)
        restart = Fraction(packets[boundary]["pts"]) * time_base
        if (
            abs(restart - first - jump - frame * boundary) > tolerance
            or abs(previous - restart - frame * (len(packets) - boundary)) > tolerance
        ):
            raise ValueError("音频跳变两侧与样本时钟不符")
    return PacketClock(
        first,
        span,
        previous,
        boundary,
        jump,
        cut_ms,
        str(packets[0].get("data_hash") or ""),
        str(packets[-1].get("data_hash") or ""),
        int(stream.get("sample_rate") or 0),
        str(stream.get("codec_name") or ""),
        time_base,
    )


def verified_frame_overlap(previous: PacketClock, current: PacketClock, gap: Fraction) -> bool:
    """跨批次仅接受单帧、摘要不同的 AAC 重叠，保留两侧原声并从前段终点接续。"""
    tolerance = Fraction(5, 1000)
    if gap >= -tolerance:
        return False
    overlap = -gap
    return (
        previous.codec_name == "aac"
        and current.codec_name == "aac"
        and previous.sample_rate in (44100, 48000)
        and current.sample_rate == previous.sample_rate
        and previous.time_base == Fraction(1, 90000)
        and current.time_base == previous.time_base
        and bool(previous.last_hash)
        and bool(current.first_hash)
        and previous.last_hash != current.first_hash
        and overlap <= Fraction(1024, previous.sample_rate) + tolerance
    )


def _real_audio_start(offset: int, previous_end: int, gap: Fraction | None) -> int:
    """按音轨包边界判断连续性，整数毫秒取整和视频切片边界不构成音频重叠。"""
    tolerance = Fraction(5, 1000)
    if gap is not None and gap < -tolerance:
        raise ValueError("真实音频批次包时间重叠，需核验媒体边界")
    if gap is not None and gap > tolerance:
        return max(offset, previous_end + round(gap * 1000))
    return max(offset, previous_end)


def dispatchable(real_sessions: tuple[UUID, ...] = ()) -> ColumnElement[bool]:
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
    source = (
        and_(
            RecordingRun.session_id.in_(real_sessions),
            RecordingRun.process_info["continuous"].as_boolean().is_(True),
            RecordingRun.process_info["synthetic"].as_boolean().is_not(True),
        )
        if real_sessions
        else RecordingRun.process_info["synthetic"].as_boolean().is_(True)
    )
    terminal = ("INTERRUPTED", "STOPPED") if real_sessions else ("INTERRUPTED", "RECONNECT_WAIT")
    return and_(
        source,
        or_(
            and_(RecordingRun.state == "RECORDING", RecordingRun.ended_at.is_(None), active),
            and_(
                RecordingRun.state.in_(terminal),
                RecordingRun.ended_at.is_not(None),
                ~recording_files_retired(),
            ),
        ),
    )


async def _mark_unverified(runtime: TaskRuntime, run_id: UUID, skipped: set[int]) -> None:
    async with runtime.database.session_factory.begin() as db:
        current = await lock_retained_run(db, run_id)
        if current is None:
            raise ValueError("录制批次不在已授权的封存范围内")
        current.process_info = {
            **current.process_info,
            "audio_unverified_batches": sorted(skipped),
        }


async def dispatch_audio(
    runtime: TaskRuntime,
    providers: ProviderRegistry,
    root: Path,
    run_id: UUID,
    *,
    missing_only: bool = False,
    real_sessions: tuple[UUID, ...] = (),
) -> list[TaskView]:
    real = bool(real_sessions)
    provider = providers.registration(ProviderCapability.ASR).provider
    if real != isinstance(provider, DeepSeekASRProvider):
        raise ValueError("录制来源与识别供应商不匹配")
    async with runtime.database.session() as db:
        run = await db.scalar(
            select(RecordingRun).where(RecordingRun.id == run_id, dispatchable(real_sessions))
        )
        if not run:
            raise ValueError("录制批次不在已授权的封存范围内")
        previous_query = select(RecordingRun, recording_files_retired()).where(
            RecordingRun.session_id == run.session_id,
            RecordingRun.run_no < run.run_no,
        )
        if not real:
            previous_query = previous_query.where(
                RecordingRun.state.in_(("INTERRUPTED", "RECONNECT_WAIT"))
            )
        previous = (await db.execute(previous_query)).all()
        if real and any(
            p.ended_at is None or p.process_info.get("deferred_archive") for p, _ in previous
        ):
            raise ValueError("前序录制尚未完成封存")
        if real:
            for prior, retired in previous:
                batches = prior.process_info.get("audio_batches") or 0
                if not retired and batches and not audio_dispatch_confirmed(prior.process_info):
                    raise ValueError("前序录制音频尚未完成登记")
        first = sum(p.process_info.get("audio_batches", 0) for p, _ in previous) if not real else 0
        # 真实录音的新批次按停顿切分。已有批次沿用原计划，不能按新阈值重切。
        pilot = real
        frozen: dict[int, dict[str, object]] = {}
        counts: dict[UUID, int] = {}
        if real:
            pieces = await db.scalars(
                select(MediaSegment).where(
                    MediaSegment.run_id.in_([run.id, *(p.id for p, _ in previous)]),
                    MediaSegment.track == "audio",
                )
            )
            for segment in pieces:
                plan = segment.source_pts.get("speech")
                if segment.run_id == run.id:
                    if not plan:
                        pilot = False
                    elif isinstance(plan, dict) and plan.get("index") == 0:
                        frozen[int(plan["batch"])] = plan
                else:
                    counts[segment.run_id] = max(
                        counts.get(segment.run_id, 0), segment.sequence_no + 1
                    )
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
    skipped = {
        item
        for item in (run.process_info.get("audio_unverified_batches") or [])
        if type(item) is int and item >= 0
    }

    folder = root / run.id.hex
    records = await asyncio.to_thread(_manifest, folder, run, real=real)
    if real:
        for prior, retired in previous:
            if not retired and prior.process_info.get("audio_batches"):
                await asyncio.to_thread(_manifest, root / prior.id.hex, prior, real=True)
            # ADR-098 保留原有分片和逐字稿，接回后不得复用这些全场序号。
            first += counts.get(prior.id, 0)
    tasks = []
    origin = None
    packet_end: Fraction | None = None
    previous_clock: PacketClock | None = None
    previous_span: tuple[int, list[tuple[int, int, int, str]]] | None = None
    samples = 0
    previous_end = records[0][0]
    next_seq = 0
    for batch_id, (index, end) in enumerate(_batches(records)):
        sequence = next_seq
        saved = frozen.get(batch_id)
        points = saved.get("points") if saved else None
        if saved and (
            saved.get("version") != VERSION
            or not isinstance(points, list)
            or not 2 <= len(points) <= 8
            or any(type(n) is not int for n in points)
        ):
            raise ValueError("已封存的切分计划不合法")
        width = len(points) - 1 if isinstance(points, list) else 1
        batch = records[index:end]
        matched = (
            sorted(
                (
                    piece
                    for piece in done.values()
                    if isinstance(piece.source_pts.get("speech"), dict)
                    and piece.source_pts["speech"].get("batch") == batch_id
                ),
                key=lambda piece: piece.sequence_no,
            )
            if real
            else []
        )
        complete = bool(matched) and (
            not isinstance(points, list) or len(matched) >= len(points) - 1
        )
        if complete or (not real and all(i in done for i in range(sequence, sequence + width))):
            prior_piece = matched[-1] if matched else done[sequence + width - 1]
            owned = matched or [done[i] for i in range(sequence, sequence + width)]
            next_seq = prior_piece.sequence_no + 1 if matched else sequence + width
            samples += sum(int(piece.source_pts["sample_count"]) for piece in owned)
            previous_end = prior_piece.end_ms
            if real:
                stored = prior_piece.source_pts.get("audio_packet_end")
                if isinstance(stored, str):
                    packet_end = Fraction(stored)
                    previous_clock = None
                else:
                    # 旧版没有包终点证据。从对应的可信封存片补核验，不猜测时间。
                    prior_parts = await asyncio.to_thread(_read, folder, index, batch)
                    previous_clock = await asyncio.to_thread(_packet_clock, prior_parts)
                    packet_end = previous_clock.end
                previous_span = (index, batch)
            continue
        if real and batch_id in skipped:
            previous_end = max(previous_end, batch[-1][1])
            packet_end = None
            previous_clock = None
            previous_span = None
            continue
        parts = await asyncio.to_thread(_read, folder, index, batch)
        clock = None
        span = None
        next_packet_end = None
        gap = None
        if real:
            try:
                clock = await asyncio.to_thread(_packet_clock, parts)
            except ValueError:
                # 不可核验的封存片只保留缺口，不猜测时间，也不阻断后续独立批次。
                logging.getLogger(__name__).warning("真实音轨不可核验，保留缺口 batch=%s", batch_id)
                skipped.add(batch_id)
                await _mark_unverified(runtime, run.id, skipped)
                previous_end = max(previous_end, batch[-1][1])
                packet_end = None
                previous_clock = None
                previous_span = None
                continue
            pts, span, next_packet_end = clock.first, clock.pcm_span, clock.end
            if packet_end is not None:
                gap = pts - packet_end
                if gap < -Fraction(5, 1000):
                    if previous_clock is None and previous_span is not None:
                        try:
                            prior_parts = await asyncio.to_thread(
                                _read, folder, previous_span[0], previous_span[1]
                            )
                            previous_clock = await asyncio.to_thread(_packet_clock, prior_parts)
                        except ValueError:
                            previous_clock = None
                    if previous_clock is not None and verified_frame_overlap(
                        previous_clock, clock, gap
                    ):
                        logging.getLogger(__name__).warning(
                            "真实音频跨批次单帧重叠，按前段终点接续 batch=%s", batch_id
                        )
                        gap = Fraction(0)
                    else:
                        logging.getLogger(__name__).warning(
                            "真实音频批次包时间重叠，保留缺口 batch=%s", batch_id
                        )
                        skipped.add(batch_id)
                        await _mark_unverified(runtime, run.id, skipped)
                        previous_end = max(previous_end, batch[-1][1])
                        packet_end = None
                        previous_clock = None
                        previous_span = None
                        continue
            # 同轮补投的下一批也必须与紧邻的上一批比较，不能一直沿用
            # 已登记前缀的终点，否则整段已处理音频会被重复计入缺口。
            packet_end = next_packet_end
            previous_clock = clock
            previous_span = (index, batch)
        else:
            pts = await asyncio.to_thread(_audio_pts, parts[0])
        if origin is None:
            if index:
                initial = await asyncio.to_thread(_read, folder, 0, records[:1])
                origin = await asyncio.to_thread(_audio_pts, initial[0])
            else:
                origin = pts
        if not real and abs((pts - origin) * 16000 - samples) > 16:
            raise ValueError("音频 PTS 与累计样本数不连续，需重新核验缺口")
        offset = records[0][0] + round((pts - origin) * 1000)
        start = _real_audio_start(offset, previous_end, gap) if real else max(previous_end, offset)
        sealed = await decode_spools(run.id, sequence, start, parts, tail=len(parts) < 5)
        if span is not None and abs(span - Fraction(sealed.sample_count, 16000)) > Fraction(
            5, 1000
        ):
            raise ValueError("真实音轨包时长与 PCM 样本数不符")
        samples += sealed.sample_count
        previous_end = sealed.end_ms
        # 正向跳变按包计数切开原 PCM，后段使用跳变后的坐标，不填静音。
        # 单帧内重叠保留两包，解码时长与源包终点分别核验。
        discontinuity = clock is not None and clock.boundary is not None
        use_plan = pilot or bool(saved) or discontinuity
        if clock and clock.boundary and clock.jump > 0:
            cut = clock.cut_ms * 16
            cuts = [0, cut, sealed.sample_count]
            if points and points != cuts:
                raise ValueError("真实音频跳变与历史切点不符")
        elif isinstance(points, list):
            cuts = points
        else:
            cuts = [0, sealed.sample_count]
            if use_plan:
                try:
                    quiet = await asyncio.to_thread(pauses, sealed.wav[44:])
                    cuts = split_points(sealed.sample_count, quiet)
                except (OSError, subprocess.SubprocessError, ValueError):
                    logging.getLogger(__name__).warning("停顿检测不可用，保留完整批次 %s", batch_id)
        chunks = divide(sealed, cuts, sequence) if use_plan else [sealed]
        if clock and clock.jump > 0:
            chunks[1] = replace(chunks[1], start_ms=chunks[1].start_ms + round(clock.jump * 1000))
            previous_end = chunks[-1].end_ms
        next_seq += len(chunks)
        for pos, chunk in enumerate(chunks):
            if chunk.seq in done:
                continue
            meta: dict[str, object] | None = (
                {
                    "version": VERSION,
                    "points": cuts,
                    **(
                        {"packet_jump": str(clock.jump), "packet_index": clock.boundary}
                        if clock and clock.boundary
                        else {}
                    ),
                    "index": pos,
                    "batch": batch_id,
                    "onsets": await asyncio.to_thread(speech_edges, chunk.wav[44:]),
                }
                if use_plan
                else None
            )
            artifact = await seal_audio(
                runtime.database,
                root,
                chunk,
                packet_end=next_packet_end if pos == len(chunks) - 1 else None,
                speech_plan=meta,
            )
            audio = AudioSegment.from_wav(
                chunk.wav,
                run_id=run.id,
                seq=chunk.seq,
                start_ms=chunk.start_ms,
                sample_count=chunk.sample_count,
            )
            tasks.append(
                await enqueue_asr(
                    runtime,
                    providers,
                    artifact_id=artifact,
                    audio=audio,
                    sequence_no=first + chunk.seq,
                )
            )
    dispatched_digest = run.process_info.get("manifest_sha256")
    if run.ended_at is not None and isinstance(dispatched_digest, str):
        proof = None
        if (
            real
            and not previous
            and not skipped
            and run.state == "STOPPED"
            and sealed_audio(run.process_info)
            and not audio_dispatch_confirmed(run.process_info)
            and packet_end is not None
            and records[0][0] == 0
            and previous_end < records[-1][1]
        ):
            proof = await asyncio.to_thread(
                _boundary, folder, records, dispatched_digest, samples, next_seq
            )
            if proof and not proof.matches(previous_end, records[-1][1], packet_end):
                proof = None
        async with runtime.database.session_factory.begin() as db:
            current = await lock_retained_run(db, run.id)
            if current is None:
                raise ValueError("录制批次不在已授权的封存范围内")
            # 只有本轮读过的清单仍是当前清单时才确认完成。并发发布最终尾片时
            # 留下旧清单的确认摘要，下一次恢复会因摘要不同而继续补齐。
            if (
                current.ended_at is not None
                and current.process_info.get("manifest_sha256") == dispatched_digest
            ):
                # 旧场次和并发完成的批次不得补写证据或改变冻结输入。
                if (
                    proof
                    and current.state == "STOPPED"
                    and sealed_audio(current.process_info)
                    and not audio_dispatch_confirmed(current.process_info)
                ):
                    current.process_info = {
                        **current.process_info,
                        "audio_boundary_v1": proof.model_dump(),
                    }
                current.process_info = {
                    **current.process_info,
                    "audio_dispatch_complete": True,
                    "audio_dispatch_sha256": dispatched_digest,
                }
    return tasks
