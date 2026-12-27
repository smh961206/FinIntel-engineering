"""AT-055/058：用内存流在外发边界切换冷却，不调用平台、媒体出口或 FFmpeg。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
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
from finintel.recording.lease import Ticket
from finintel.recording.preflight import ManualStop
from finintel.recording.supervisor import FeedGuard, TrialStream


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize(
    "stage", ["queued", "official", "hint", "playlist", "prefetch", "own", "reconnect"]
)
def test_new_media_request_obeys_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: Platform, stage: str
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
        cursor_data={"session_id": str(scope), "revision": 3, "provider_room_id": "2"},
        last_success_at=datetime.now(UTC),
    )
    lease = SessionLease(platform, uuid4(), b"fixture", 0, 10)
    sessions = Mock(maintain_recording=AsyncMock(return_value=lease))
    paused = stage == "queued"
    checked = asyncio.Event()
    events: list[str] = []
    info: dict[str, Any] = {}
    url = "https://media.example.org/live." + ("m3u8" if stage == "playlist" else "flv")

    @asynccontextmanager
    async def session() -> AsyncIterator[AsyncMock]:
        yield AsyncMock(scalar=AsyncMock(return_value=cursor))

    async def cooling_down() -> bool:
        if paused:
            checked.set()
        return paused

    async def request(*args: Any, guard: FeedGuard) -> dict[str, object]:
        nonlocal paused
        if stage == "official":
            paused = True
        await guard()
        events.append("official")
        return {}

    async def routes(*args: Any, **kwargs: Any) -> AsyncIterator[tuple[str, str]]:
        yield "PLAY_INFO", url

    async def update(ticket: Ticket, data: dict[str, Any]) -> None:
        nonlocal paused
        info.update(data)
        if stage == "hint" and data.get("media_requested"):
            paused = True
        if data.get("source_reconnect_reason") == "STATUS_STALE":
            events.append("wait")
            paused = False

    async def connect(*args: Any) -> tuple[asyncio.StreamReader, Mock]:
        events.append("blocked" if paused else "connected")
        reader = asyncio.StreamReader()
        reader.feed_data(MEDIA_OK + media.HEADER)
        reader.feed_eof()
        return reader, Mock(drain=AsyncMock(), wait_closed=AsyncMock())

    async def fetch(*args: Any, **kwargs: Any) -> tuple[str, bytes]:
        nonlocal paused
        events.append("segment" if paused else "playlist")
        paused = True
        return url, b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\npart.ts\n#EXT-X-ENDLIST\n"

    tag = b"\x08\x00\x00\x03" + bytes(7) + b"\xaf\x01\x01" + (14).to_bytes(4, "big")

    async def tags(reader: Any, guard: FeedGuard, **kwargs: Any) -> AsyncIterator[bytes]:
        nonlocal paused
        if stage == "reconnect" and events == ["connected"]:
            paused = True
            raise ConnectionError
        if stage in ("own", "prefetch"):
            paused = True
            if stage == "own":
                cursor.cursor_data["reason"] = "LIMITED"
            kwargs["warn"]()
            # 允许预取先完成，再交付仍然到达的原流。
            await asyncio.sleep(0)
            await guard()
            await kwargs["recovered"]()
        yield tag
        raise ManualStop("MANUAL")

    async def capture(
        session: Any, creator: Any, stream: TrialStream, *, before_start: Any, **kwargs: Any
    ) -> Mock:
        ticket = Ticket(creator, scope, uuid4(), 1, 1)
        await before_start(ticket)
        async for piece in stream.chunks:
            if piece == tag:
                events.append("received")
        return Mock(videos=[], run_id=ticket.run_id)

    sessions.request = request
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
        media_hint=None
        if stage == "official"
        else ("enter" if platform == "douyin" else "bili_play_info", {}),
    )
    monkeypatch.setattr(trial, "_live", AsyncMock(return_value=True))
    monkeypatch.setattr(trial, "_cooling_down", cooling_down)
    monkeypatch.setattr(media, "live_rolling_policy", Mock())
    monkeypatch.setattr(media, "PgLeaseStore", Mock(return_value=Mock(update=update)))
    monkeypatch.setattr(media, "RecorderSupervisor", Mock(return_value=Mock(capture=capture)))
    monkeypatch.setattr(media, "_target", AsyncMock())
    monkeypatch.setattr(media, "_require_current", AsyncMock())
    monkeypatch.setattr(media, "bili_routes", routes)
    monkeypatch.setattr(media, "douyin_flvs", Mock(return_value=[url]))
    monkeypatch.setattr(media, "fetch_resource", fetch)
    monkeypatch.setattr(media, "flv_tags", tags)
    monkeypatch.setattr(asyncio, "open_unix_connection", connect)
    recovery = AsyncMock()
    monkeypatch.setattr(media, "recover_real_prefix", recovery)
    asyncio.run(asyncio.wait_for(trial(account, lease, scope), timeout=2))
    recovery.assert_not_awaited()
    if stage == "queued":
        assert not trial.used
        assert not info
        assert not events
    elif stage in ("official", "hint", "playlist"):
        # 抖音在采用后备 HLS 前先从官方 enter 查找可用的 FLV。
        expected = ["official", "playlist"] if platform == "douyin" else ["playlist"]
        assert events == (expected if stage == "playlist" else [])
        assert info["precheck_transient"] == "STATUS_STALE"
        assert "precheck_terminal" not in info
    elif stage == "reconnect":
        assert events == ["connected", "wait", "connected", "received"]
        assert info["stream_reconnect_count"] == 1
    else:
        assert events == ["connected", "received"]
        assert sessions.maintain_recording.await_count == 2
    if stage != "own":
        assert checked.is_set()
