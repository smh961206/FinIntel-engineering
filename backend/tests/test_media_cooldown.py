"""AT-055/058：用内存流在外发边界切换冷却，不调用平台、媒体出口或 FFmpeg。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from finintel.auth.bili_media import MEDIA_LIMITED, MEDIA_OK
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionLease
from finintel.auth.poll_errors import Limited
from finintel.collection.live_poll import LivePoll
from finintel.collection.rooms import Observation
from finintel.db.models import MonitorCursor, PlatformAccount
from finintel.recording import bili_trial as media
from finintel.recording.lease import Ticket
from finintel.recording.preflight import ManualStop
from finintel.recording.supervisor import FeedGuard, TrialStream


class JointCooldown(Protocol):
    """联合回归由另一业务发起真实的临时库冷却写入。"""

    async def page_limit(self) -> None: ...
    async def live_limit(self, delay: float | None) -> None: ...
    async def cooling_down(self) -> bool: ...
    def reach_deadline(self) -> None: ...


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize(
    "stage",
    [
        "queued",
        "official",
        "hint",
        "playlist",
        "prefetch",
        "own",
        "reconnect",
        "prefetch_429",
        "reconnect_429",
        "hls_429",
        "hls_write_timeout_429",
        "hls_paused",
    ],
)
def test_new_media_request_obeys_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: Platform, stage: str
) -> None:
    asyncio.run(exercise_media(tmp_path, monkeypatch, platform, stage))


async def exercise_media(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: Platform,
    stage: str,
    joint: JointCooldown | None = None,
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
    hls = stage == "playlist" or stage.startswith("hls_")
    url = "https://media.example.org/live." + ("m3u8" if hls else "flv")
    segment = b"G" + bytes(187)
    writing = asyncio.Event()
    release = asyncio.Event()

    async def save(*args: Any) -> None:
        nonlocal paused
        if stage == "hls_write_timeout_429" and saved.await_count == 1:
            events.append("timeout")
            raise TimeoutError
        if stage == "prefetch_429":
            writing.set()
            await release.wait()
            if joint is not None:
                await joint.live_limit(args[-1])
                paused = True
        events.append("saved")

    poll = LivePoll(Mock(), sessions, Mock(), platform)
    saved = AsyncMock(side_effect=save)
    monkeypatch.setattr(poll, "save", saved)

    @asynccontextmanager
    async def session() -> AsyncIterator[AsyncMock]:
        yield AsyncMock(scalar=AsyncMock(return_value=cursor))

    async def cooling_down() -> bool:
        limited = paused if joint is None else await joint.cooling_down()
        if limited:
            checked.set()
        return limited

    async def request(*args: Any, guard: FeedGuard) -> dict[str, object]:
        nonlocal paused
        if stage == "official":
            paused = True
        await guard()
        events.append("official")
        if stage == "prefetch_429":
            raise Limited("90")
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
            if joint is not None:
                joint.reach_deadline()
            paused = False

    async def connect(*args: Any, limit: int) -> tuple[asyncio.StreamReader, Mock]:
        events.append("blocked" if paused else "connected")
        reader = asyncio.StreamReader(limit=limit)
        limited = stage == "reconnect_429" and len(events) > 1
        reader.feed_data(MEDIA_LIMITED if limited else MEDIA_OK + media.HEADER)
        reader.feed_eof()
        return reader, Mock(drain=AsyncMock(), wait_closed=AsyncMock())

    async def fetch(*args: Any, **kwargs: Any) -> tuple[str, bytes]:
        nonlocal paused
        if args[3] == url:
            events.append("playlist")
            paused = stage == "playlist"
            return url, (
                b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\npart.ts\n"
                b"#EXTINF:2,\nlast.ts\n#EXT-X-ENDLIST\n"
            )
        events.append("segment")
        if args[3].endswith("last.ts"):
            raise Limited("90")
        paused = stage == "hls_paused"
        if paused and joint is not None:
            await joint.page_limit()
        return args[3], segment

    tag = b"\x08\x00\x00\x03" + bytes(7) + b"\xaf\x01\x01" + (14).to_bytes(4, "big")

    async def tags(reader: Any, guard: FeedGuard, **kwargs: Any) -> AsyncIterator[bytes]:
        nonlocal paused
        if stage == "reconnect" and events == ["connected"]:
            if joint is not None:
                await joint.page_limit()
            paused = True
            raise ConnectionError
        if stage in ("own", "prefetch", "prefetch_429"):
            if joint is not None and stage == "prefetch":
                await joint.page_limit()
            paused = stage != "prefetch_429"
            if stage == "own":
                cursor.cursor_data["reason"] = "LIMITED"
            kwargs["warn"]()
            if stage == "prefetch_429":
                # 在预取已收到 429、落库尚未完成时恰好恢复原流。
                await writing.wait()
                asyncio.get_running_loop().call_soon(release.set)
            elif stage == "prefetch" and joint is not None:
                # 先等真实的临时库查询读到冷却，再恢复原流。单次交出事件循环
                # 不保证查询完成，过早恢复会取消尚在排队的预取。
                await checked.wait()
            else:
                await asyncio.sleep(0)
            await guard()
            await kwargs["recovered"]()
        yield tag
        if stage == "reconnect_429":
            raise ConnectionError
        raise ManualStop("MANUAL")

    async def capture(
        session: Any, creator: Any, stream: TrialStream, *, before_start: Any, **kwargs: Any
    ) -> Mock:
        ticket = Ticket(creator, scope, uuid4(), 1, 1)
        await before_start(ticket)
        async for piece in stream.chunks:
            if piece in (tag, segment):
                events.append("received")
        if stage.startswith("hls_") or stage == "reconnect_429":
            events.append("sealed")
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
        report_limit=poll.capture_limited,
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
    poll.on_live = trial
    retry = AsyncMock(return_value=None)
    monkeypatch.setattr(poll, "_hot_retry_delay", retry)
    await asyncio.wait_for(poll._capture(account, lease, scope), timeout=2)
    recovery.assert_not_awaited()
    if stage == "hls_write_timeout_429":
        assert saved.await_count == 2
        saved.assert_awaited_with(account, Observation(), "LIMITED", 90)
        retry.assert_not_awaited()
    elif stage.endswith("_429"):
        delay = None if stage == "reconnect_429" else 90
        saved.assert_awaited_once_with(account, Observation(), "LIMITED", delay)
    else:
        saved.assert_not_awaited()
    if platform == "douyin" and hls:
        # 抖音在采用后备 HLS 前先从官方 enter 查找可用的 FLV。
        assert events.pop(0) == "official"
    if stage == "queued":
        assert not trial.used
        assert not info
        assert not events
    elif stage in ("official", "hint", "playlist"):
        assert events == (["playlist"] if stage == "playlist" else [])
        assert info["precheck_transient"] == "STATUS_STALE"
        assert "precheck_terminal" not in info
    elif stage == "reconnect":
        assert events == ["connected", "wait", "connected", "received"]
        assert info["stream_reconnect_count"] == 1
    elif stage == "prefetch_429":
        assert events == ["connected", "official", "saved", "received"]
    elif stage == "reconnect_429":
        assert events == ["connected", "received", "connected", "saved", "sealed"]
        assert info["stop_reason"] == "LIMITED"
    elif stage == "hls_429":
        assert events == ["playlist", "segment", "received", "segment", "saved", "sealed"]
        assert info["stop_reason"] == "LIMITED"
    elif stage == "hls_write_timeout_429":
        assert events == [
            "playlist",
            "segment",
            "received",
            "segment",
            "timeout",
            "sealed",
            "saved",
        ]
        assert info["stop_reason"] == "LIMITED"
    elif stage == "hls_paused":
        assert events == ["playlist", "segment", "received", "sealed"]
        assert info["stop_reason"] == "STATUS_STALE"
    else:
        assert events == ["connected", "received"]
        assert sessions.maintain_recording.await_count == 2
    if stage != "own" and not stage.endswith("_429"):
        assert checked.is_set()
