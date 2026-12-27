"""M1-02 / AT-003。用内存 FLV 和可控时钟区分收件、守卫、续录与封存。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from finintel.auth.bili_media import MEDIA_OK
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionLease
from finintel.db.models import MonitorCursor, PlatformAccount
from finintel.recording import bili_trial as media
from finintel.recording.flv_continuity import with_timestamp
from finintel.recording.lease import Ticket
from finintel.recording.preflight import ManualStop
from finintel.recording.supervisor import TrialStream
from test_flv_continuity import tag

CONFIG = tag(8, 0, b"\xaf\x00aac") + tag(9, 0, b"\x17\x00\0\0\0avc")
BEFORE_VIDEO = tag(9, 1000, b"\x17\x01\0\0\x17before")
BEFORE_AUDIO = tag(8, 1000, b"\xaf\x01before")
AFTER_AUDIO = tag(8, 700000, b"\xaf\x01after")
AFTER_VIDEO = tag(9, 700030, b"\x17\x01\0\0\0after")
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize("scenario", ["normal", "slow_tail", "slow_head", "manual_stop", "partial"])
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
        now_ms += 1
        cursor.last_success_at = EPOCH + timedelta(milliseconds=now_ms)
        cursor.cursor_data["probe_started_at"] = cursor.last_success_at.isoformat()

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

    async def connect(*args: Any) -> tuple[Reader, Mock]:
        nonlocal now_ms
        if writers:
            writers[-1].close.assert_called_once()
            now_ms = 3500
        reader = Reader()
        body = AFTER_AUDIO + AFTER_VIDEO if writers else BEFORE_VIDEO + BEFORE_AUDIO + partial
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
    assert info["media_attempts"] == len(writers) == 2
    assert info["stream_reconnect_count"] == 1
    writers[-1].close.assert_called_once()
    prefix = media.HEADER + CONFIG + BEFORE_VIDEO + BEFORE_AUDIO
    if scenario == "manual_stop":
        assert b"".join(received) == prefix
        assert "stream_first_media_after_reconnect_at" not in info
        assert "last_stream_input_gap_ms" not in info
        assert "last_stream_recovery_ms" not in info
        return
    assert info["stop_reason"] == "OFFLINE"
    gap = first_after - 2000
    assert info["last_stream_input_gap_ms"] == info["last_stream_gap_ms"] == gap
    assert info["max_stream_input_gap_ms"] == gap
    assert info["last_stream_recovery_ms"] == gap - tail_wait - 1
    assert (
        info["stream_first_media_after_reconnect_at"]
        == (EPOCH + timedelta(milliseconds=first_after)).isoformat()
    )
    assert b"".join(received) == (
        prefix + with_timestamp(AFTER_AUDIO, 1000 + gap) + with_timestamp(AFTER_VIDEO, 1030 + gap)
    )
