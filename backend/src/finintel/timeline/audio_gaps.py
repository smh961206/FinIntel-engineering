"""逐字稿只使用有音频影响的缺口。原始录制与视频回放仍保留全部缺口。"""

from bisect import bisect_left, bisect_right
from datetime import UTC, datetime
from fractions import Fraction
from hashlib import sha256
from itertools import accumulate
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, MediaSegment, RecordingGap, RecordingRun
from finintel.recording.media_discontinuity import MAX_AUDIO_JOIN_MS

MAX_AUDIO_HOLE_DRIFT_MS = 500


def video_boundary(
    gap: RecordingGap, left: MediaSegment, right: MediaSegment, sound: MediaSegment
) -> bool:
    """只接受同一运行内相邻视频边界、整段被一片有效 PCM 覆盖的取整差。"""
    samples = sound.source_pts.get("sample_count")
    return (
        gap.reason == "MEDIA_GAP"
        and gap.precision == "PTS"
        and gap.end_ms is not None
        and 0 < gap.end_ms - gap.start_ms <= 5
        and left.track == right.track == "video"
        and sound.track == "audio"
        and left.run_id == right.run_id == sound.run_id
        and right.sequence_no == left.sequence_no + 1
        and left.end_ms == gap.start_ms
        and right.start_ms == gap.end_ms
        and sound.start_ms <= gap.start_ms
        and sound.end_ms >= gap.end_ms
        and sound.source_pts.get("sample_rate") == 16000
        and type(samples) is int
        and samples > 0
        and abs(samples - (sound.end_ms - sound.start_ms) * 16) < 16
    )


def audio_join_boundary(
    gap: RecordingGap, joins: set[tuple[int, int]], sound: MediaSegment
) -> bool:
    """回放已核验的连续音频接头，不把视频切片差当成逐字稿断流。"""
    samples = sound.source_pts.get("sample_count")
    return (
        gap.reason == "MEDIA_GAP"
        and gap.precision == "PTS"
        and gap.end_ms is not None
        and (gap.start_ms, gap.end_ms) in joins
        and 0 < gap.end_ms - gap.start_ms <= MAX_AUDIO_JOIN_MS
        and sound.track == "audio"
        and sound.start_ms <= gap.start_ms
        and sound.end_ms >= gap.end_ms
        and sound.source_pts.get("sample_rate") == 16000
        and type(samples) is int
        and samples > 0
        and abs(samples - (sound.end_ms - sound.start_ms) * 16) < 16
    )


def pcm_covered_gap(gap: RecordingGap, sound: MediaSegment) -> bool:
    """已按包时钟登记的连续 PCM 覆盖视频缺口时，逐字稿不按该缺口切开。"""
    samples = sound.source_pts.get("sample_count")
    return (
        gap.reason == "MEDIA_GAP"
        and gap.precision == "PTS"
        and gap.end_ms is not None
        and gap.end_ms > gap.start_ms
        and sound.track == "audio"
        and sound.start_ms <= gap.start_ms
        and sound.end_ms >= gap.end_ms
        and sound.source_pts.get("sample_rate") == 16000
        and type(samples) is int
        and samples > 0
        and abs(samples - (sound.end_ms - sound.start_ms) * 16) < 16
        and isinstance(sound.source_pts.get("audio_packet_end"), str)
    )


def _packet_clock(piece: MediaSegment, *, start: bool = False) -> Fraction | None:
    pts = piece.source_pts
    count = pts.get("sample_count")
    clock = pts.get("audio_packet_start" if start else "audio_packet_end")
    if (
        piece.track != "audio"
        or pts.get("sample_rate") != 16000
        or type(count) is not int
        or count <= 0
        or abs(count - (piece.end_ms - piece.start_ms) * 16) >= 16
        or not isinstance(clock, str)
    ):
        return None
    try:
        return Fraction(clock)
    except (ValueError, ZeroDivisionError):
        return None


def packet_gap(gap: RecordingGap, left: MediaSegment, right: MediaSegment) -> bool:
    """仅匹配同次运行中可用相邻包时钟和样本数独立证明的长缺口。"""
    if (
        gap.reason not in ("MEDIA_GAP", "MEDIA_DISCONTINUITY")
        or gap.precision != "PTS"
        or gap.end_ms is None
        or gap.end_ms - gap.start_ms < 1000
        or left.run_id != right.run_id
        or left.sequence_no + 1 != right.sequence_no
        or abs(gap.start_ms - left.end_ms) > 500
        or abs(gap.end_ms - right.start_ms) > 500
        or right.start_ms <= left.end_ms
    ):
        return False
    return packet_hole(gap, left, right)


def packet_hole(gap: RecordingGap, left: MediaSegment, right: MediaSegment) -> bool:
    """包时钟已证明的音频空洞与登记缺口相交时，按该空洞投影。"""
    if (
        gap.reason not in ("MEDIA_GAP", "MEDIA_DISCONTINUITY")
        or gap.precision != "PTS"
        or gap.end_ms is None
        or gap.end_ms - gap.start_ms < 1000
        or left.run_id != right.run_id
        or left.sequence_no + 1 != right.sequence_no
        or right.start_ms <= left.end_ms
        or gap.start_ms >= right.start_ms
        or gap.end_ms <= left.end_ms
    ):
        return False
    left_end = _packet_clock(left)
    right_end = _packet_clock(right)
    if left_end is None or right_end is None:
        return False
    measured = (right_end - left_end) * 1000 - Fraction(right.source_pts["sample_count"], 16)
    return measured > 0 and abs(measured - (right.start_ms - left.end_ms)) <= 5


def audio_hole_boundary(gap: RecordingGap, left: MediaSegment, right: MediaSegment) -> bool:
    """登记缺口覆盖同一音频空洞时，允许按实际音频边界投影。

    ADR-252 不要求登记缺口长达一秒。只有 ADR-224 的包时钟宽漂移匹配有该限制。
    相邻音频片已直接给出可用范围，不依赖两侧都带包时钟。只接受与同一空洞
    大部分重叠且两端时钟漂移均不超过 500ms 的登记，避免把邻近的其他缺口
    错配到本空洞；数据库中的原始 RecordingGap 不改写。
    """

    if (
        gap.reason not in ("MEDIA_GAP", "MEDIA_DISCONTINUITY")
        or gap.precision != "PTS"
        or gap.end_ms is None
        or gap.end_ms <= gap.start_ms
        or left.track != "audio"
        or right.track != "audio"
        or left.run_id != right.run_id
        or left.sequence_no + 1 != right.sequence_no
        or right.start_ms <= left.end_ms
    ):
        return False
    hole = right.start_ms - left.end_ms
    overlap = min(gap.end_ms, right.start_ms) - max(gap.start_ms, left.end_ms)
    return (
        overlap > 0
        and overlap * 2 >= min(gap.end_ms - gap.start_ms, hole)
        and abs(gap.start_ms - left.end_ms) <= MAX_AUDIO_HOLE_DRIFT_MS
        and abs(gap.end_ms - right.start_ms) <= MAX_AUDIO_HOLE_DRIFT_MS
    )


def adjacent_pcm_join(gap: RecordingGap, left: MediaSegment, right: MediaSegment) -> bool:
    """视频 5 毫秒切片差若落在两片连续 PCM 接头上，逐字稿不按该缺口切开。"""
    if (
        gap.reason != "MEDIA_GAP"
        or gap.precision != "PTS"
        or gap.end_ms is None
        or not 0 < gap.end_ms - gap.start_ms <= 5
        or left.run_id != right.run_id
        or left.sequence_no + 1 != right.sequence_no
        or left.end_ms != right.start_ms
        or left.start_ms > gap.start_ms
        or right.end_ms < gap.end_ms
    ):
        return False
    left_end = _packet_clock(left)
    if left_end is None:
        return False
    # 停顿切分时仅批首登记首包、批尾登记终点。两侧包时钟直接相等才能替代右片末包。
    # 若同时存在终点，仍须满足原有样本数核验，不能让矛盾证据通过。
    if "audio_packet_start" in right.source_pts:
        start = _packet_clock(right, start=True)
        if start is None or abs(start - left_end) > Fraction(5, 1000):
            return False
        if "audio_packet_end" not in right.source_pts:
            return start == left_end
    right_end = _packet_clock(right)
    if right_end is None:
        return False
    measured = (right_end - left_end) * 1000 - Fraction(right.source_pts["sample_count"], 16)
    return abs(measured) <= 5


_EFFECTIVE = datetime(2026, 12, 31, 8, 30, 10, tzinfo=UTC)
_REPAIR_SESSION = "dfa7927e6714656a06dd6acac6d0b9c137718bb1620ace063945e56b79ea732d"


async def completion_enabled(db: AsyncSession, session: UUID) -> bool:
    """不让旧场次在发布后批量进入付费处理。仅批准的历史场或切点后新发现并入库的场次。"""
    if sha256(str(session).encode("ascii")).hexdigest() == _REPAIR_SESSION:
        return True
    future = select(LiveSession.id).where(
        LiveSession.id == session,
        LiveSession.created_at > _EFFECTIVE,
        LiveSession.detected_at > _EFFECTIVE,
    )
    return (await db.scalar(select(future.exists()))) is True


def continuous_video_join(
    gap: RecordingGap,
    videos: tuple[MediaSegment, MediaSegment],
    left: MediaSegment,
    right: MediaSegment,
) -> bool:
    """视频分片不相接时，以两片 PCM 的完整包时钟和样本数证明音轨接续。"""
    before, after = videos
    if (
        gap.reason != "MEDIA_GAP"
        or gap.precision != "PTS"
        or gap.end_ms is None
        or not 0 < gap.end_ms - gap.start_ms <= MAX_AUDIO_JOIN_MS
        or not (before.run_id == after.run_id == left.run_id == right.run_id)
        or before.track != "video"
        or after.track != "video"
        or before.sequence_no + 1 != after.sequence_no
        or before.end_ms != gap.start_ms
        or after.start_ms != gap.end_ms
        or left.sequence_no + 1 != right.sequence_no
        or not left.start_ms <= gap.start_ms < left.end_ms == right.start_ms < gap.end_ms
        or right.end_ms < gap.end_ms
    ):
        return False
    prior_end = None
    for piece in (left, right):
        speech = piece.source_pts.get("speech")
        if not isinstance(speech, dict) or any(
            key in speech
            for key in ("packet_jump", "packet_jumps", "resume_sample", "excluded_spool")
        ):
            return False
        start, end = _packet_clock(piece, start=True), _packet_clock(piece)
        if start is None or end is None or start >= end:
            return False
        if abs((end - start) * 16000 - piece.source_pts["sample_count"]) >= 1:
            return False
        # MPEG-TS 时基为 90 kHz。仅允许一个刻度的舍入误差，不填补音频空洞。
        if prior_end is not None and abs(start - prior_end) > Fraction(1, 90000):
            return False
        prior_end = end
    return True


async def audio_gaps(db: AsyncSession, session: UUID, *, lock: bool = False) -> list[RecordingGap]:
    query = (
        select(RecordingGap)
        .execution_options(populate_existing=True)
        .where(RecordingGap.session_id == session)
    )
    gaps = list(await db.scalars(query.with_for_update() if lock else query))
    joins: set[tuple[int, int]] = set()
    for run in await db.scalars(select(RecordingRun).where(RecordingRun.session_id == session)):
        pairs = run.process_info.get("audio_joins")
        if run.process_info.get("media_gap_validation") != "VERIFIED" or not isinstance(
            pairs, list
        ):
            continue
        for pair in pairs:
            if (
                isinstance(pair, list)
                and len(pair) == 2
                and all(type(value) is int for value in pair)
                and 0 < pair[1] - pair[0] <= MAX_AUDIO_JOIN_MS
            ):
                joins.add((pair[0], pair[1]))
    projectable = [
        g
        for g in gaps
        if g.end_ms is not None
        and g.end_ms > g.start_ms
        and g.reason in ("MEDIA_GAP", "MEDIA_DISCONTINUITY")
        and g.precision == "PTS"
    ]
    if not projectable:
        return gaps
    parts = await db.scalars(
        select(MediaSegment)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .where(
            RecordingRun.session_id == session,
            MediaSegment.start_ms
            <= max(g.end_ms or 0 for g in projectable) + MAX_AUDIO_HOLE_DRIFT_MS,
            MediaSegment.end_ms >= min(g.start_ms for g in projectable) - MAX_AUDIO_HOLE_DRIFT_MS,
        )
    )
    video = {}
    audio = []
    for part in parts:
        if part.track == "video":
            video[part.run_id, part.sequence_no] = part
        else:
            audio.append(part)
    boundaries = {
        (run, left.end_ms): (left, right)
        for (run, seq), left in video.items()
        if (right := video.get((run, seq + 1))) is not None
    }
    by_seq = {(p.run_id, p.sequence_no): p for p in audio}
    # 同场可能有多次录制或重叠片。按起点和截至每片的最远终点二分，
    # 把同一次运行的下一片也纳入范围，避免遗漏跨接头或落在空洞内的缺口。
    audio.sort(key=lambda p: p.start_ms)
    starts = [p.start_ms for p in audio]
    neighbors = [by_seq.get((p.run_id, p.sequence_no + 1)) for p in audio]
    ends = list(
        accumulate(
            (
                max(p.end_ms, q.end_ms) if q else p.end_ms
                for p, q in zip(audio, neighbors, strict=True)
            ),
            max,
        )
    )
    apply_join: bool | None = None
    ignored = set()
    projected = {}
    for gap in projectable:
        assert gap.end_ms is not None
        small = gap.end_ms - gap.start_ms <= MAX_AUDIO_JOIN_MS
        matches = []
        for i in range(bisect_right(ends, gap.start_ms), bisect_left(starts, gap.end_ms)):
            a, b = audio[i], neighbors[i]
            boundary = boundaries.get((a.run_id, gap.start_ms))
            if gap.reason == "MEDIA_GAP" and (
                pcm_covered_gap(gap, a)
                or (small and boundary and video_boundary(gap, *boundary, a))
                or (small and audio_join_boundary(gap, joins, a))
                or (small and b and adjacent_pcm_join(gap, a, b))
            ):
                ignored.add(gap.id)
                break
            if small and b and boundary and continuous_video_join(gap, boundary, a, b):
                if apply_join is None:
                    apply_join = await completion_enabled(db, session)
                if apply_join:
                    ignored.add(gap.id)
                    break
            if b and (packet_hole(gap, a, b) or audio_hole_boundary(gap, a, b)):
                matches.append((a, b))
        if gap.id in ignored:
            continue
        if len(matches) == 1:
            a, b = matches[0]
            # 不修改 ORM 原行。录像、封存和回放仍使用原始记录。
            projected[gap.id] = RecordingGap(
                id=gap.id,
                session_id=session,
                start_ms=a.end_ms,
                end_ms=b.start_ms,
                reason=gap.reason,
                precision=gap.precision,
            )
    return [projected.get(g.id, g) for g in gaps if g.id not in ignored]
