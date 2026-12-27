"""关场时核对 TS 音视频时钟。只处理音轨重新归零产生的表观尾差。"""

import json
import subprocess
from collections.abc import Sequence
from fractions import Fraction
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import MediaSegment, RecordingGap, RecordingRun

from .audio_status import audio_dispatch_confirmed

# MPEG-TS 使用 90 kHz。只在首片起点偏移可核验时进行归因，不按尾差大小豁免。
TICKS_PER_MS = 90
MAX_START_OFFSET_MS = 500
# 与 dispatch._packet_clock 的包时钟和 PCM 采样复核精度一致。
CLOCK_TOLERANCE_MS = 5


def _edges(data: bytes) -> tuple[int, int, int, int]:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "mpegts",
            "-show_entries",
            "stream=index,codec_type,time_base:packet=stream_index,pts,dts,duration,flags",
            "-of",
            "json",
            "pipe:0",
        ],
        input=data,
        capture_output=True,
        check=True,
        timeout=10,
    )
    if result.stderr:
        raise ValueError("首尾片包时钟不可读")
    probe = json.loads(result.stdout)
    streams = probe["streams"]
    if len(streams) != 2 or any(s["time_base"] != "1/90000" for s in streams):
        raise ValueError("首尾片需要单一音视频轨和可核验的 TS 时基")
    rows: dict[str, list[dict[str, Any]]] = {"audio": [], "video": []}
    tracks = {s["index"]: s["codec_type"] for s in streams}
    for packet in probe["packets"]:
        if (
            "C" in packet["flags"]
            or any(type(packet[k]) is not int for k in ("pts", "dts", "duration"))
            or not 0 < packet["duration"] <= 90000
        ):
            raise ValueError("首尾片缺少完整时间戳")
        rows[tracks[packet["stream_index"]]].append(packet)
    audio, video = rows["audio"], rows["video"]
    if not audio or not video:
        raise ValueError("首尾片缺少音视频包")
    return (
        video[0]["dts"],
        audio[0]["pts"],
        audio[-1]["pts"] + audio[-1]["duration"],
        max(p["pts"] + p["duration"] for p in video),
    )


class AudioBoundary(BaseModel):
    """只随首次确认的最终清单保存。原有 PCM 位置、逐字稿和录像不变。"""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    manifest_sha256: str
    video_dts: int
    audio_pts: int
    audio_end: int
    video_end: int
    samples: int
    pieces: int

    def matches(self, pcm_ms: int, duration_ms: int, packet_end: Fraction) -> bool:
        # 会话从视频解码时钟开始，识别片从首个音频包重新归零。
        # PCM 逐批向上取整会累积，另以全部真实采样数核对音轨跨度。
        return (
            0 < self.audio_pts - self.video_dts <= MAX_START_OFFSET_MS * TICKS_PER_MS
            and self.audio_end >= self.video_end > self.audio_pts
            and self.audio_end == packet_end * 90000
            and abs(self.video_end - self.video_dts - duration_ms * TICKS_PER_MS) <= TICKS_PER_MS
            and abs((self.audio_end - self.audio_pts) * 16 - self.samples * TICKS_PER_MS)
            <= CLOCK_TOLERANCE_MS * 16 * TICKS_PER_MS
            and 0 < pcm_ms < duration_ms
            and 0 <= pcm_ms * 16 - self.samples < 16 * self.pieces
        )


def measure_boundary(
    first: bytes, last: bytes, digest: str, samples: int, pieces: int
) -> AudioBoundary:
    start = _edges(first)
    end = start if first is last else _edges(last)
    return AudioBoundary(
        manifest_sha256=digest,
        video_dts=start[0],
        audio_pts=start[1],
        audio_end=end[2],
        video_end=end[3],
        samples=samples,
        pieces=pieces,
    )


def sealed_audio(info: dict[str, Any]) -> bool:
    return (
        info.get("manifest") == "manifest.json"
        and info.get("synthetic") is False
        and info.get("continuous") is True
        and info.get("stop_reason") == "OFFLINE"
        and info.get("media_gap_validation") == "VERIFIED"
        and info.get("media_validation_state") is None
        and not info.get("tail_unverified")
        and not info.get("deferred_archive")
        and not info.get("audio_unverified_batches")
        and not info.get("media_gaps")
        and not info.get("gaps")
    )


async def verified_audio_tail(db: AsyncSession, session: UUID, pcm_end: int, extent: int) -> bool:
    """兼容仅核验唯一尾差的调用方。"""
    return await verified_audio_gaps(db, session, [(pcm_end, extent)], extent)


async def verified_audio_gaps(
    db: AsyncSession, session: UUID, gaps: Sequence[tuple[int, int]], extent: int
) -> bool:
    """逐项核对完整差集。旧场缺少批首时钟，只能沿用唯一尾差核验。"""
    if not gaps or gaps[-1][1] != extent:
        return False
    pcm_end = gaps[-1][0]
    if not 0 < extent - pcm_end <= MAX_START_OFFSET_MS + CLOCK_TOLERANCE_MS:
        return False
    runs = (
        await db.scalars(
            select(RecordingRun)
            .where(
                RecordingRun.session_id == session,
                ~select(RecordingGap.id).where(RecordingGap.session_id == session).exists(),
            )
            .limit(2)
        )
    ).all()
    if len(runs) != 1:
        return False
    run = runs[0]
    info = run.process_info
    if (
        run.state != "STOPPED"
        or run.ended_at is None
        or info.get("start_ms") != 0
        or info.get("last_end_ms") != extent
        or not sealed_audio(info)
        or not audio_dispatch_confirmed(info)
        or not info.get("audio_boundary_v1")
    ):
        return False
    try:
        proof = AudioBoundary.model_validate(info["audio_boundary_v1"])
        if proof.manifest_sha256 != info["manifest_sha256"]:
            return False
        rows = await db.execute(
            select(
                MediaSegment.track,
                MediaSegment.sequence_no,
                MediaSegment.start_ms,
                MediaSegment.end_ms,
                MediaSegment.source_pts["sample_rate"],
                MediaSegment.source_pts["sample_count"],
                MediaSegment.source_pts["audio_packet_end"],
                MediaSegment.source_pts["audio_packet_start"],
            )
            .where(MediaSegment.run_id == run.id)
            .order_by(MediaSegment.sequence_no)
        )
        video_end = previous = pieces = samples = registered_ms = 0
        joins: list[tuple[int, int]] = []
        packet = None
        for track, seq, start, end, rate, count, packet_end, packet_start in rows:
            if track == "video":
                video_end = max(video_end, end)
                continue
            if (
                track != "audio"
                or seq != pieces
                or start < previous
                or end <= start
                or rate != 16000
                or type(count) is not int
                or not 0 <= (end - start) * 16 - count < 16
            ):
                return False
            if len(gaps) > 1:
                # 每一批均需有连续包链。停顿切出的批内小片没有独立首末包。
                if not pieces or packet is not None:
                    if not isinstance(packet_start, str):
                        return False
                    first = Fraction(packet_start)
                    ticks = first * 90000
                    if ticks.denominator != 1:
                        return False
                    if not pieces:
                        if ticks != proof.audio_pts:
                            return False
                    elif not isinstance(packet, str) or first != Fraction(packet):
                        return False
                    elapsed = (ticks - proof.audio_pts) / TICKS_PER_MS
                    # 包起点按毫秒四舍五入，PCM 片长向上取整。两套时钟必须
                    # 从首包及累计样本独立还原该接头，不能仅凭缺口大小放行。
                    if abs(elapsed * 16 - samples) >= 16 or start != max(previous, round(elapsed)):
                        return False
                elif packet_start is not None or start != previous:
                    return False
            if start > previous:
                joins.append((previous, start))
            previous, packet = end, packet_end
            samples += count
            registered_ms += end - start
            pieces += 1
        return (
            previous == pcm_end
            and joins == list(gaps[:-1])
            and video_end == extent
            and samples == proof.samples
            and pieces == proof.pieces
            and isinstance(packet, str)
            and proof.matches(registered_ms, extent, Fraction(packet))
        )
    except (ValueError, ZeroDivisionError):
        return False
