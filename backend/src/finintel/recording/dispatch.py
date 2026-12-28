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

from sqlalchemy import select

from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.models import ProviderCapability
from finintel.ai.providers import ProviderRegistry
from finintel.db.models import (
    MediaHold,
    MediaSegment,
    RecordingRun,
    Task,
)
from finintel.live_media import seal_audio
from finintel.pipeline_observation import observe_audio_read
from finintel.recording.access import lock_fd
from finintel.runtime.service import TaskRuntime, TaskView
from finintel.transcription import AudioSegment
from finintel.transcription.persistence import enqueue_asr

from .audio import AudioSegment as DecodedAudio
from .audio import decode_spools
from .audio_boundary import AudioBoundary, measure_boundary, sealed_audio
from .audio_status import audio_dispatch_confirmed as audio_dispatch_confirmed
from .audio_status import spool_confirmed
from .diagnostics import _folder
from .retirement import dispatchable as dispatchable
from .retirement import lock_retained_run, recording_files_retired
from .speech import VERSION, divide, pauses, speech_edges, split_points


def _sealed_bytes(folder: Path, name: str, limit: int) -> bytes:
    with _folder(folder) as directory:
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            lock_fd(fd)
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
    with _folder(folder):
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
class PacketJump:
    index: int
    cut_ms: int
    delta: Fraction
    repeated: bool = False


@dataclass(frozen=True)
class PacketClock:
    first: Fraction
    pcm_span: Fraction
    end: Fraction
    jumps: tuple[PacketJump, ...] = ()
    first_hash: str = ""
    last_hash: str = ""
    sample_rate: int = 0
    codec_name: str = ""
    time_base: Fraction = Fraction(0)

    def evidence(self) -> dict[str, object]:
        if not self.jumps:
            return {}
        if len(self.jumps) == 1:
            # 旧任务必须复用完全相同的切点和证据。
            item = self.jumps[0]
            return {"packet_jump": str(item.delta), "packet_index": item.index}
        return {
            "packet_jumps": [[item.index, str(item.delta)] for item in self.jumps],
            **({"resume_sample": self.jumps[-1].cut_ms * 16} if self.jumps[0].repeated else {}),
        }


def _split_at_jumps(
    sealed: DecodedAudio, jumps: tuple[PacketJump, ...], points: object
) -> tuple[list[int], list[DecodedAudio]]:
    # 连续零值区间不送识别，保留原批次的采样坐标与各跳变证据。
    # points 仍按一项任务一个终点计数，第二项的实际起点由 resume_sample 记录。
    silent_middle = len(jumps) > 1 and jumps[0].repeated
    if silent_middle:
        cuts = [0, jumps[0].cut_ms * 16, sealed.sample_count]
    else:
        cuts = [0, *(item.cut_ms * 16 for item in jumps), sealed.sample_count]
    if points is not None and points != cuts:
        raise ValueError("真实音频跳变与历史切点不符")
    if silent_middle:
        resume = jumps[-1].cut_ms * 16
        first, middle, last = divide(sealed, [0, cuts[1], resume, sealed.sample_count], sealed.seq)
        if any(middle.wav[44:]):
            raise ValueError("真实音轨重采样后零值区间不符")
        shift = round(sum(j.delta for j in jumps) * 1000)
        return cuts, [first, replace(last, seq=sealed.seq + 1, start_ms=last.start_ms + shift)]
    chunks = divide(sealed, cuts, sealed.seq)
    elapsed = Fraction(0)
    for pos, item in enumerate(jumps, 1):
        elapsed += item.delta
        chunks[pos] = replace(chunks[pos], start_ms=chunks[pos].start_ms + round(elapsed * 1000))
    return cuts, chunks


def _audio_span(parts: tuple[bytes, ...]) -> tuple[Fraction, Fraction, Fraction]:
    clock = _packet_clock(parts)
    return clock.first, clock.pcm_span, clock.end


def _verify_aac_frames(
    parts: tuple[bytes, ...], stream: dict[str, object], packet_pts: list[int], samples: int
) -> None:
    """包时长不能证明 SBR 输出。只有同一音轨逐包解出对应的 2048 样本帧才采纳。"""
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-threads",
                "1",
                "-protocol_whitelist",
                "pipe",
                "-f",
                "mpegts",
                "-select_streams",
                "a:0",
                "-show_frames",
                "-show_entries",
                "frame=pts,nb_samples:stream=time_base,codec_name,sample_rate,profile,channels",
                "-of",
                "json",
                "pipe:0",
            ],
            input=b"".join(parts),
            capture_output=True,
            timeout=10,
            check=True,
        )
        data = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("真实音轨 AAC 解码核验失败") from exc
    frames = data.get("frames") if isinstance(data, dict) else None
    if (
        result.stderr
        or not isinstance(frames, list)
        or data.get("streams") != [stream]
        or len(frames) != len(packet_pts)
        or any(
            not isinstance(frame, dict)
            or type(frame.get("pts")) is not int
            or frame["pts"] != pts
            or type(frame.get("nb_samples")) is not int
            or frame["nb_samples"] != samples
            for frame, pts in zip(frames, packet_pts, strict=True)
        )
    ):
        raise ValueError("真实音轨 AAC 逐帧采样与包时钟不符")


def _verify_silent_frames(
    parts: tuple[bytes, ...], channels: int, count: int, left: int, right: int
) -> None:
    """逐声道原采样浮点核验，避免降混抵消和量化吞掉微弱信号。"""
    try:
        result = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-xerror",
                "-nostdin",
                "-threads",
                "1",
                "-protocol_whitelist",
                "pipe",
                "-f",
                "mpegts",
                "-i",
                "pipe:0",
                "-map",
                "0:a:0",
                "-t",
                "61",
                "-f",
                "f32le",
                "pipe:1",
            ],
            input=b"".join(parts),
            capture_output=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("真实音轨零值核验失败") from exc
    stride = 1024 * channels * 4
    if (
        result.stderr
        or len(result.stdout) != stride * count
        or any(result.stdout[(left - 1) * stride : (right + 1) * stride])
    ):
        raise ValueError("真实音轨重复包及中间区间未证实全零")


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
            "packet=pts,duration,flags,data_hash:stream=time_base,codec_name,sample_rate,profile,channels",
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
    jumps: list[PacketJump] = []
    stream = data["streams"][0]
    frame_samples = 1024
    for index, packet in enumerate(packets):
        pts = Fraction(packet["pts"]) * time_base
        length = Fraction(packet["duration"]) * time_base
        if "C" in packet.get("flags", "") or not 0 < length <= 1:
            raise ValueError("真实音轨存在坏包或无效时长")
        if previous is not None and abs(pts - previous) > tolerance:
            # 冻结计划至多八个端点。允许多处独立可证的前跳，重叠只沿用单帧规则。
            prior = packets[index - 1]
            rate = int(stream.get("sample_rate", 0))
            delta = pts - previous
            if (
                not jumps
                and stream.get("profile") in ("HE-AAC", "HE-AACv2")
                and rate in (44100, 48000)
                and abs(length - Fraction(2048, rate)) <= time_base
            ):
                frame_samples = 2048
            repeated = packet.get("data_hash") == prior.get("data_hash")
            if (
                len(jumps) >= (32 if repeated else 6)
                or (jumps and repeated != jumps[0].repeated)
                or (repeated and (delta <= 0 or stream.get("profile") != "LC"))
                or (frame_samples == 2048 and delta < 0)
                or (jumps and (delta < 0 or jumps[0].delta < 0))
                or stream.get("codec_name") != "aac"
                or rate not in (44100, 48000)
                or time_base != Fraction(1, 90000)
                or pts <= Fraction(prior["pts"]) * time_base
                or not packet.get("data_hash")
                or not prior.get("data_hash")
            ):
                raise ValueError("真实音轨存在未解析的包边界或缺口")
            cut_ms = round(Fraction(frame_samples * index * 1000, rate))
            jumps.append(PacketJump(index, cut_ms, delta, repeated))
        previous = pts + length
        duration += length
    assert previous is not None
    # MPEG-TS 将 AAC 44.1 kHz 的每包时长截为 2089 个时钟刻度，
    # 相加会累积舍入误差。首尾 PTS 只需使用一次末包时长。
    span = previous - first - sum(item.delta for item in jumps)
    if abs(span - duration) > max(tolerance, len(data["packets"]) * time_base):
        raise ValueError("真实音轨累计时间偏差超限")
    if jumps:
        frame = Fraction(frame_samples, int(stream["sample_rate"]))
        if any(abs(Fraction(p["duration"]) * time_base - frame) > time_base for p in packets):
            raise ValueError("真实音轨包时长与采样率不符")
        # 每个连续区间独立复核，禁止中间两段的误差相互抵消。
        start = 0
        for stop in [*(item.index for item in jumps), len(packets)]:
            last = packets[stop - 1]
            length = (
                Fraction(last["pts"]) + Fraction(last["duration"]) - Fraction(packets[start]["pts"])
            ) * time_base
            if abs(length - frame * (stop - start)) > tolerance:
                raise ValueError("音频跳变两侧与样本时钟不符")
            start = stop
        if frame_samples == 2048 or jumps[0].repeated:
            if abs(span - len(packets) * frame) > tolerance or any(
                type(p["pts"]) is not int or not p.get("data_hash") for p in packets
            ):
                raise ValueError("真实音轨 AAC 缺少可靠的采样或包证据")
            _verify_aac_frames(parts, stream, [p["pts"] for p in packets], frame_samples)
            if jumps[0].repeated:
                channels = stream.get("channels")
                if type(channels) is not int or channels not in (1, 2) or span > 60:
                    raise ValueError("真实音轨零值核验范围无效")
                _verify_silent_frames(
                    parts, channels, len(packets), jumps[0].index, jumps[-1].index
                )
    return PacketClock(
        first,
        span,
        previous,
        tuple(jumps),
        str(packets[0].get("data_hash") or ""),
        str(packets[-1].get("data_hash") or ""),
        int(stream.get("sample_rate") or 0),
        str(stream.get("codec_name") or ""),
        time_base,
    )


def _verified_clock(parts: tuple[bytes, ...]) -> PacketClock:
    """对首次解析异常的同一组已验摘要分片只复核一次，绝不放宽边界或重发 ASR。"""
    try:
        return _packet_clock(parts)
    except (ValueError, subprocess.SubprocessError):
        return _packet_clock(parts)


def _isolated_spool(
    folder: Path,
    index: int,
    batch: list[tuple[int, int, int, str]],
    saved: dict[str, object] | None,
) -> tuple[tuple[bytes, ...], PacketClock, int]:
    """一次只隔离一片物理缺失或摘要不符的内部 TS。左右须由独立时钟证实。"""
    left: list[bytes] = []
    right: list[bytes] = []
    frozen = saved.get("excluded_spool") if saved else None
    hole = frozen if type(frozen) is int else None
    if saved and (hole is None or not index < hole < index + len(batch) - 1):
        raise ValueError("不能改变已派发批次的封存范围")
    for i, record in enumerate(batch, index):
        if i == hole:
            continue
        try:
            (piece,) = _read(folder, i, [record])
        except (FileNotFoundError, ValueError):
            if hole is not None or not index < i < index + len(batch) - 1:
                raise
            hole = i
            continue
        (left if hole is None or i < hole else right).append(piece)
    if type(hole) is not int or not left or not right:
        raise ValueError("未定位唯一损坏片")
    a, b = _packet_clock(tuple(left)), _packet_clock(tuple(right))
    parts = tuple(left + right)
    clock = _packet_clock(parts)
    if (
        a.jumps
        or b.jumps
        or len(clock.jumps) != 1
        or clock.jumps[0].repeated
        or b.first <= a.end
        or clock.jumps[0].delta != b.first - a.end
        or clock.first != a.first
        or clock.end != b.end
        or abs(clock.jumps[0].cut_ms - a.pcm_span * 1000) > 1
        or (a.codec_name, a.sample_rate, a.time_base) != (b.codec_name, b.sample_rate, b.time_base)
    ):
        raise ValueError("无法证明损坏片两侧的采样边界")
    return parts, clock, hole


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
    # 已核过的 TS 无需重新拆批。独立录像可以在同一 TS 摘要下迟到。
    if (
        real
        and missing_only
        and spool_confirmed(run.process_info)
        and "audio_review_v1" in run.process_info
    ):
        from .audio_review import review_audio

        if not audio_dispatch_confirmed(run.process_info):
            return await review_audio(runtime, providers, root, run)
        return []
    async with runtime.database.session() as db:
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
                if not retired and batches and not spool_confirmed(prior.process_info):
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
    with observe_audio_read(run):
        records = await asyncio.to_thread(_manifest, folder, run, real=real)
    if real:
        for prior, retired in previous:
            if not retired and prior.process_info.get("audio_batches"):
                with observe_audio_read(prior):
                    await asyncio.to_thread(_manifest, root / prior.id.hex, prior, real=True)
            # ADR-098 保留原有分片和逐字稿，接回后不得复用这些全场序号。
            first += counts.get(prior.id, 0)
    tasks = []
    origin = None
    packet_end: Fraction | None = None
    previous_clock: PacketClock | None = None
    previous_span: tuple[int, list[tuple[int, int, int, str]]] | None = None
    samples = 0
    registered_ms = 0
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
            registered_ms += sum(piece.end_ms - piece.start_ms for piece in owned)
            previous_end = prior_piece.end_ms
            if real:
                stored = prior_piece.source_pts.get("audio_packet_end")
                if isinstance(stored, str):
                    packet_end = Fraction(stored)
                    previous_clock = None
                else:
                    # 旧版没有包终点证据。从对应的可信封存片补核验，不猜测时间。
                    with observe_audio_read(run):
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
        clock = None
        excluded = None
        with observe_audio_read(run):
            try:
                if saved and "excluded_spool" in saved:
                    parts, clock, excluded = await asyncio.to_thread(
                        _isolated_spool, folder, index, batch, saved
                    )
                else:
                    parts = await asyncio.to_thread(_read, folder, index, batch)
            except (FileNotFoundError, ValueError):
                if (
                    not real
                    or saved
                    or not run.process_info.get("auto_identity")
                    or len(batch) < 3
                    or sum(item[2] for item in batch) > 128 * 1024**2
                ):
                    raise
                parts, clock, excluded = await asyncio.to_thread(
                    _isolated_spool, folder, index, batch, None
                )
        span = None
        next_packet_end = None
        gap = None
        if real:
            try:
                if clock is None:
                    clock = await asyncio.to_thread(_verified_clock, parts)
            except ValueError:
                if saved:
                    raise  # 已封存部分切点，不能把未完成的后半批静默跳过。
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
        jumps = clock.jumps if clock else ()
        use_plan = pilot or bool(saved) or bool(jumps)
        if saved and clock:
            evidence = clock.evidence()
            if ("resume_sample" in saved or "resume_sample" in evidence) and any(
                saved.get(key) != evidence.get(key) for key in ("resume_sample", "packet_jumps")
            ):
                raise ValueError("真实音频跳变与历史恢复位置不符")
        if jumps and jumps[0].delta > 0:
            cuts, chunks = _split_at_jumps(sealed, jumps, points)
            previous_end = chunks[-1].end_ms
        else:
            cuts = points if isinstance(points, list) else [0, sealed.sample_count]
            if use_plan and not isinstance(points, list):
                try:
                    quiet = await asyncio.to_thread(pauses, sealed.wav[44:])
                    cuts = split_points(sealed.sample_count, quiet)
                except (OSError, subprocess.SubprocessError, ValueError):
                    logging.getLogger(__name__).warning("停顿检测不可用，保留完整批次 %s", batch_id)
            chunks = divide(sealed, cuts, sequence) if use_plan else [sealed]
        next_seq += len(chunks)
        registered_ms += sum(chunk.end_ms - chunk.start_ms for chunk in chunks)
        for pos, chunk in enumerate(chunks):
            if chunk.seq in done:
                continue
            meta: dict[str, object] | None = (
                {
                    "version": VERSION,
                    "points": cuts,
                    **(clock.evidence() if clock else {}),
                    **({"excluded_spool": excluded} if excluded is not None else {}),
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
                # 仅批首保存原始包时钟。片内发生跳变的批次不能证明连续。
                packet_start=clock.first if pos == 0 and clock and not clock.jumps else None,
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
            # 累计样本只与登记片长比较。片间空档由读取方逐个复核原始包边界。
            if proof and not proof.matches(registered_ms, records[-1][1], packet_end):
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
                # 只为自动录制的新清单启用。历史已确认清单不因 Worker 升级而产生新任务。
                if (
                    real
                    and missing_only
                    and current.process_info.get("auto_identity")
                    and not spool_confirmed(current.process_info)
                    and not current.process_info.get("manual_stop")
                ):
                    extent = current.process_info.get(
                        "recovered_video_end_ms", current.process_info.get("last_end_ms")
                    )
                    if type(extent) is int and extent > 0:
                        pending = current.state == "INTERRUPTED" or (
                            extent > previous_end and not proof
                        )
                        current.process_info = {
                            **current.process_info,
                            "audio_review_v1": {
                                "manifest": dispatched_digest,
                                "state": "PENDING" if pending else "CHECKED",
                                "end_ms": extent,
                                "skipped": sorted(skipped),
                                "audio_end_ms": previous_end,
                            },
                        }
                current.process_info = {
                    **current.process_info,
                    "audio_dispatch_complete": True,
                    "audio_dispatch_sha256": dispatched_digest,
                }
    return tasks
