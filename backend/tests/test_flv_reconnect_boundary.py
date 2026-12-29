"""M1-02 / AT-003。用内存 FLV 和可控时钟区分收件、守卫、续录与封存。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.bili_media import MEDIA_OK
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionLease
from finintel.db.models import MonitorCursor, PlatformAccount
from finintel.recording import bili_trial as media
from finintel.recording.flv_continuity import FlvContinuity, timestamp, with_timestamp
from finintel.recording.flv_timeline import FlvTimeline
from finintel.recording.lease import Ticket, Video
from finintel.recording.media_discontinuity import MEDIA_DISCONTINUITY, scan_media_gaps
from finintel.recording.media_progress import MediaStalled
from finintel.recording.preflight import ManualStop
from finintel.recording.rolling import RollingIndex
from finintel.recording.session import Gap, Session
from finintel.recording.supervisor import TrialStream, _prepare_manifest
from test_flv_continuity import tag

CONFIG = tag(8, 0, b"\xaf\x00aac") + tag(9, 0, b"\x17\x00\0\0\0avc")
BEFORE_VIDEO = tag(9, 1000, b"\x17\x01\0\0\x17before")
BEFORE_AUDIO = tag(8, 1000, b"\xaf\x01before")
AFTER_AUDIO = tag(8, 700000, b"\xaf\x01after")
AFTER_VIDEO = tag(9, 700030, b"\x17\x01\0\0\0after")
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize(
    "scenario",
    [
        "normal",
        "slow_tail",
        "slow_head",
        "manual_stop",
        "partial",
        "old_probe",
        "empty",
        "changed",
        "regressed",
    ],
)
def test_flv_reconnect_receipt_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: Platform, scenario: str
) -> None:
    scope = uuid4()
    account = PlatformAccount(
        id=uuid4(),
        creator_id=uuid4(),
        platform=platform,
        external_uid="1",
        room_id="2",
        web_rid="2",
        room_binding_revision=3,
    )
    cursor = MonitorCursor(
        state="LIVE",
        last_success_at=EPOCH,
        cursor_data={"session_id": str(scope), "revision": 3, "provider_room_id": "2"},
    )
    lease = SessionLease(platform, uuid4(), b"fixture", 0, 60)
    info: dict[str, Any] = {}
    received: list[bytes] = []
    writers: list[Mock] = []
    now_ms = 0
    first_after = 5507 if scenario in ("slow_head", "manual_stop") else 3507
    tail_wait = 300 if scenario == "slow_tail" else 0
    partial = AFTER_VIDEO[:13] if scenario == "partial" else b""
    resumed = {
        "empty": tag(18, 999999, b"script") + tag(9, 900000, b"\x17\x02\0\0\0"),
        "changed": tag(8, 0, b"\xaf\x00changed") + AFTER_AUDIO,
        "regressed": AFTER_AUDIO + with_timestamp(AFTER_VIDEO, 698000),
    }.get(scenario, AFTER_AUDIO + AFTER_VIDEO)

    @asynccontextmanager
    async def session() -> AsyncIterator[AsyncMock]:
        yield AsyncMock(scalar=AsyncMock(return_value=cursor))

    async def maintain(*args: Any) -> SessionLease:
        nonlocal now_ms
        await asyncio.sleep(0)  # 允许 EOF 后的独立复核执行。
        if now_ms == 2000:
            now_ms += tail_wait
        elif now_ms == first_after:
            if scenario == "manual_stop":
                raise ManualStop("MANUAL")
            if scenario == "slow_head":
                now_ms += 300
        return lease

    async def recheck(*args: Any) -> None:
        nonlocal now_ms
        # 旧探测迟到，完成时间晚于 EOF 仍不足以放行。只推进测试时钟。
        now_ms += 8001 if scenario == "old_probe" else 1
        cursor.last_success_at = EPOCH + timedelta(milliseconds=now_ms)
        started = EPOCH if scenario == "old_probe" else cursor.last_success_at
        cursor.cursor_data["probe_started_at"] = started.isoformat()

    class Reader(asyncio.StreamReader):
        async def readexactly(self, n: int) -> bytes:
            nonlocal now_ms
            try:
                data = await super().readexactly(n)
            except asyncio.IncompleteReadError:
                now_ms += 1
                if len(writers) == 2:
                    cursor.state = "OFFLINE"
                raise
            if data == BEFORE_AUDIO[11:]:
                now_ms = 2000
            elif data == AFTER_AUDIO[11:]:
                now_ms = first_after
            return data

    async def connect(*args: Any, limit: int) -> tuple[Reader, Mock]:
        nonlocal now_ms
        if writers:
            writers[-1].close.assert_called_once()
            now_ms = 3500
        reader = Reader(limit=limit)
        body = resumed if writers else BEFORE_VIDEO + BEFORE_AUDIO + partial
        reader.feed_data(MEDIA_OK + media.HEADER + CONFIG + body)
        reader.feed_eof()
        writers.append(Mock(drain=AsyncMock(), wait_closed=AsyncMock()))
        return reader, writers[-1]

    async def capture(
        session: Any, creator: Any, stream: TrialStream, *, before_start: Any, **kwargs: Any
    ) -> Mock:
        ticket = Ticket(creator, scope, uuid4(), 1, 1)
        await before_start(ticket)
        async for piece in stream.chunks:
            received.append(piece)
        return Mock(videos=[], run_id=ticket.run_id)

    async def update(ticket: Ticket, data: dict[str, Any]) -> None:
        info.update(data)

    url = "https://media.example.org/live.flv"

    async def routes(*args: Any, **kwargs: Any) -> AsyncIterator[tuple[str, str]]:
        yield "PLAY_INFO", url

    sessions = Mock(maintain_recording=maintain, request=AsyncMock())
    trial = media.BiliTrial(
        scope,
        Mock(session=session),
        sessions,
        AsyncMock(),
        tmp_path,
        tmp_path / "unused",
        direct=True,
        platform=platform,
        provider_room_id="2",
        auto_identity="fixture",
        recheck=recheck,
        media_hint=("enter" if platform == "douyin" else "bili_play_info", {}),
    )
    # 仅推进录制器的收件时钟。事件循环沿用真实时钟，阻塞仍会触发测试超时。
    clock = Mock(wraps=asyncio)
    dates = Mock(wraps=datetime)
    dates.now.side_effect = lambda tz: EPOCH + timedelta(milliseconds=now_ms)
    monkeypatch.setattr(media, "asyncio", clock)
    clock.IncompleteReadError = asyncio.IncompleteReadError
    monkeypatch.setattr(media, "datetime", dates)
    monkeypatch.setattr(trial, "_cooling_down", AsyncMock(return_value=False))
    monkeypatch.setattr(media, "live_rolling_policy", Mock())
    monkeypatch.setattr(media, "PgLeaseStore", Mock(return_value=Mock(update=update)))
    monkeypatch.setattr(media, "RecorderSupervisor", Mock(return_value=Mock(capture=capture)))
    monkeypatch.setattr(media, "_target", AsyncMock())
    monkeypatch.setattr(media, "_require_current", AsyncMock())
    monkeypatch.setattr(media, "bili_routes", routes)
    monkeypatch.setattr(media, "douyin_flvs", Mock(return_value=[url]))
    clock.open_unix_connection = connect
    recovery = AsyncMock()
    monkeypatch.setattr(media, "recover_real_prefix", recovery)

    async def run() -> None:
        base = asyncio.get_running_loop().time()
        clock.get_running_loop.return_value = Mock(time=lambda: base + now_ms / 1000)
        await asyncio.wait_for(trial(account, lease, scope), timeout=2)

    asyncio.run(run())
    recovery.assert_not_awaited()
    sessions.request.assert_not_awaited()
    expected_opens = 1 if scenario == "old_probe" else 2
    assert info["media_attempts"] == len(writers) == expected_opens
    assert info.get("stream_reconnect_count", 0) == expected_opens - 1
    writers[-1].close.assert_called_once()
    prefix = media.HEADER + CONFIG + BEFORE_VIDEO + BEFORE_AUDIO
    if scenario in ("manual_stop", "old_probe", "empty", "changed"):
        assert b"".join(received) == prefix
        assert "stream_first_media_after_reconnect_at" not in info
        assert "last_stream_input_gap_ms" not in info
        assert "last_stream_recovery_ms" not in info
        if scenario == "old_probe":
            assert info["stop_reason"] == "STREAM_ENDED"
        if scenario == "changed":
            assert info["source_config_changed_track"] == "audio"
            assert trial.continue_from is not None
        return
    gap = first_after - 2000
    assert info["last_stream_input_gap_ms"] == info["last_stream_gap_ms"] == gap
    assert info["max_stream_input_gap_ms"] == gap
    assert info["last_stream_recovery_ms"] == gap - tail_wait - 1
    assert (
        info["stream_first_media_after_reconnect_at"]
        == (EPOCH + timedelta(milliseconds=first_after)).isoformat()
    )
    with_audio = prefix + with_timestamp(AFTER_AUDIO, 1000 + gap)
    if scenario == "regressed":
        assert info["source_clock_regression_track"] == "video"
        assert trial.continue_from is not None
        assert b"".join(received) == with_audio
        return
    assert info["stop_reason"] == "OFFLINE"
    assert b"".join(received) == with_audio + with_timestamp(AFTER_VIDEO, 1030 + gap)


@pytest.mark.parametrize(
    ("boundary", "interval_ms", "dual_ms"),
    [
        ("inside", 1507, 1444),
        ("adjacent", 1507, 1444),
        ("outer", 1507, 1444),
        ("one_track", 1507, None),
        ("unverified", 1507, None),
        ("inside", 313, 250),
        ("inside", 312, None),
    ],
)
def test_reconnect_gap_uses_sealed_packet_intersection(
    tmp_path: Path, boundary: str, interval_ms: int, dual_ms: int | None
) -> None:
    # 合成 DTS、展示偏移与包时长，仅验证不同计量能同时成立，不还原真实场次。
    continuity = FlvContinuity()
    for value in (BEFORE_VIDEO, BEFORE_AUDIO):
        assert continuity.accept(value, now=2.0) == value
    first = 2.0 + interval_ms / 1000
    assert continuity.begin(resumed=True, now=first - 0.007) == interval_ms - 7
    audio = continuity.accept(AFTER_AUDIO, now=first)
    video = continuity.accept(AFTER_VIDEO, now=first + 0.001)
    assert audio is not None
    assert video is not None
    assert continuity.inserted_gap_ms == interval_ms
    source = media.HEADER + CONFIG + BEFORE_VIDEO + BEFORE_AUDIO + audio + video
    timeline = FlvTimeline(repair=True)
    assert timeline.feed(source) + timeline.finish() == source
    assert timeline.media_tags == 4

    def packet(value: bytes, duration: int) -> tuple[Decimal, Decimal]:
        cts = int.from_bytes(value[13:16], signed=True) if value[0] == 9 else 0
        pts = Decimal(timestamp(value) + cts)
        return pts, pts + duration

    left = {"audio": [packet(BEFORE_AUDIO, 23)], "video": [packet(BEFORE_VIDEO, 40)]}
    right = {"audio": [packet(audio, 23)], "video": [packet(video, 40)]}
    origin = 9000
    finish = 1000 + interval_ms + 30 + 40
    if boundary in ("outer", "adjacent"):
        end, start = (1063, 2507) if boundary == "outer" else (1750, 1750)
        spans = [(0, end), (start, finish)]
        ranges = [left, right]
    else:
        spans = [(0, finish)]
        ranges = [{track: left[track] + right[track] for track in left}]
        if boundary == "one_track":
            # 独立的音轨连续样本，只有视频有空档。
            ranges[0]["audio"] = [
                (Decimal(t), Decimal(t + 23)) for t in range(1000, finish - 22, 23)
            ]

    # 只用临时目录内的占位字节和合成包范围。走实际 CSV、摘要、会话和封存清单逻辑。
    for kind, ext in (("video", "mkv"), ("spool", "ts")):
        with (tmp_path / f"{kind}.csv").open("w", encoding="utf-8") as csv:
            for i, (a, b) in enumerate(spans):
                name = f"{kind}-{i:06d}.{ext}"
                (tmp_path / name).write_bytes(name.encode())
                csv.write(f"{name},{Decimal(a) / 1000},{Decimal(b) / 1000}\n")
    state = Session(uuid4(), EPOCH, last_end_ms=origin, run_no=1).begin_run()
    ticket = Ticket(uuid4(), state.session_id, uuid4(), state.run_no, 1, trial=True)
    index = RollingIndex(tmp_path, ticket, origin)
    with patch("finintel.recording.media_discontinuity._packet_ranges") as probe:
        probe.side_effect = ValueError("缺少包证据") if boundary == "unverified" else ranges
        result, videos, manifest = _prepare_manifest(
            tmp_path, ticket, state, origin, index, continuous=True
        )
    assert [(v.start_ms, v.end_ms) for v in videos] == [(origin + a, origin + b) for a, b in spans]
    assert result.session.last_end_ms == origin + finish
    if boundary == "unverified":
        assert not result.gaps
        assert manifest["media_gap_validation"] == "PENDING"
        assert "media_gaps" not in manifest
        return
    assert manifest["media_gap_validation"] == "VERIFIED"
    outer = boundary == "outer"
    start_ms = origin + 1063
    if dual_ms is None:
        assert result.gaps == ()
        assert manifest["media_gaps"] == []
        return
    reason = "MEDIA_GAP" if outer else MEDIA_DISCONTINUITY
    expected = Gap(start_ms, start_ms + dual_ms, reason, "PTS")
    assert result.gaps == (expected,)
    assert manifest["media_gaps"] == ([] if outer else [asdict(expected)])
    assert manifest["spool_gaps"] == ([[expected.start_ms, expected.end_ms]] if outer else [])


def test_video_first_reconnect_keeps_receipt_gap_separate_from_dual_gap(tmp_path: Path) -> None:
    # 12 月 29 日的包时钟。只用合成标签，恢复时视频先到，音频晚 4 毫秒。
    continuity = FlvContinuity()
    v0 = tag(9, 447385, b"\x27\x01\0\0\0v")
    a0 = with_timestamp(BEFORE_AUDIO, 447370)
    assert continuity.accept(a0, now=0.99) == a0
    assert continuity.accept(v0, now=1.0) == v0
    assert continuity.begin(resumed=True, now=8.686) == 7686
    v1 = continuity.accept(AFTER_VIDEO, now=1.0 + 5.030 + 2.685)
    a1 = continuity.accept(with_timestamp(AFTER_AUDIO, 700034), now=8.72)
    assert v1 is not None
    assert a1 is not None
    assert (timestamp(v1), timestamp(a1)) == (455100, 455104)
    assert continuity.inserted_gap_ms == 7715

    def packet(value: bytes, duration: int) -> tuple[Decimal, Decimal]:
        start = Decimal(timestamp(value) - 419905)
        return start, start + duration

    ranges = {"video": [packet(v0, 40), packet(v1, 40)], "audio": [packet(a0, 21), packet(a1, 21)]}
    video = Video("video-000000.mkv", "a" * 64, 1, 406828, 469024)
    with patch("finintel.recording.media_discontinuity._packet_ranges", return_value=ranges):
        gaps = scan_media_gaps(tmp_path, (video,), 406828)
    assert gaps == (Gap(434348, 442023, MEDIA_DISCONTINUITY, "PTS"),)


@pytest.mark.parametrize("stage", ["DEADLINE", "HEADER", "PAYLOAD", "BUFFERED"])
def test_stall_diagnosis_distinguishes_local_pause_and_partial_tag(
    stage: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = uuid4()

    async def run() -> None:
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        tags = [with_timestamp(BEFORE_AUDIO, i * 21) for i in range(9)]
        reader.feed_data(b"".join(tags))
        receipt = media._FlvReceipt(run_id=run_id)
        stream = media.flv_tags(reader, AsyncMock(), continuous=True, receipt=receipt)
        with patch.object(loop, "time", return_value=loop.time()) as clock:
            for item in tags:
                assert await anext(stream) == item
            clock.return_value += 5.030 if stage != "DEADLINE" else 0.01
            if stage == "BUFFERED":
                reader.feed_data(BEFORE_VIDEO)
                assert await anext(stream) == BEFORE_VIDEO
                assert receipt.local_wait_ms == 5030
                assert not caplog.records
                return
            if stage == "PAYLOAD":
                reader.feed_data(BEFORE_VIDEO[:-1])
            if stage == "DEADLINE":
                # 临近截止点收到脚本，之后仅等了 20 毫秒，脚本不能刷新媒体进度。
                clock.return_value += 3.98
                reader.feed_data(tag(18, 1, b"private"))
                assert (await anext(stream))[0] == 18
                clock.return_value += 0.02
            else:
                # 当前缓冲耗尽，再读时触发超时，避免测试依赖真实的网络等待。
                previous = reader.readexactly

                async def read(size: int) -> bytes:
                    if stage == "PAYLOAD" and size == 11:
                        return await previous(size)
                    raise TimeoutError("private")

                monkeypatch.setattr(reader, "readexactly", read)
            with pytest.raises(MediaStalled, match="FLV_MEDIA_STALLED"):
                await anext(stream)
            assert len(caplog.records) == 1
            assert f"run={run_id} stage={stage} " in caplog.text
            assert "private" not in caplog.text
            if stage == "DEADLINE":
                assert "probe=False last_local_ms=20" in caplog.text
            else:
                assert "probe=True last_local_ms=5030 audio_idle_ms=5030" in caplog.text

    asyncio.run(run())


def test_local_pause_drains_buffer_but_does_not_mask_silence() -> None:
    async def run() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(BEFORE_VIDEO + BEFORE_AUDIO)
        receipt = media._FlvReceipt()
        stream = media.flv_tags(reader, AsyncMock(), continuous=True, receipt=receipt)
        assert await anext(stream) == BEFORE_VIDEO
        await asyncio.sleep(0.07)
        assert await anext(stream) == BEFORE_AUDIO
        assert receipt.local_wait_ms >= 60
        with pytest.raises(MediaStalled):
            await asyncio.wait_for(anext(stream), 1)

    with patch.object(media, "MEDIA_IDLE_SECONDS", 0.04):
        asyncio.run(run())


def test_transfer_is_once_and_bound_to_identity_and_prior_run() -> None:
    from finintel.recording.flv_transfer import FlvTransfer

    async def run() -> None:
        session, prior = uuid4(), uuid4()

        def transfer() -> FlvTransfer:
            return FlvTransfer(
                session,
                prior,
                "identity",
                asyncio.StreamReader(),
                Mock(is_closing=Mock(return_value=False)),
                (CONFIG,),
                "host",
                "PLAY_INFO",
            )

        good = transfer()
        assert good.claim(session, prior, "identity")
        assert not good.claim(session, prior, "identity")
        for a, b, c in [
            (uuid4(), prior, "identity"),
            (session, uuid4(), "identity"),
            (session, prior, "other"),
        ]:
            bad = transfer()
            assert not bad.claim(a, b, c)
            assert bad.timer.cancelled()
        expired = transfer()
        expired.expires = 0
        assert not expired.claim(session, prior, "identity")

    asyncio.run(run())
