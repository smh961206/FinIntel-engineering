"""双平台自动录制的开关、房间归属和媒体边界。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import h11
import pytest

from finintel.auth.bili_media import RedirectRejected, _redirect, media_host
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionLease
from finintel.auth.poll_errors import (
    EnterUnavailable,
    Limited,
    PollTemporary,
    VerificationStopped,
    temporary_http_error,
)
from finintel.collection.live_poll import Changed, LivePoll, enter_failure_code, hot_retry_delay
from finintel.collection.rooms import Observation
from finintel.config.loader import ConfigLoadError, load_effective_settings
from finintel.config.models import Role
from finintel.db.models import PlatformAccount, RecordingRun
from finintel.recording.douyin import (
    douyin_enter_live,
    douyin_flv,
    douyin_flvs,
    douyin_reflow_as_enter,
)
from finintel.recording.preflight import PreflightBlocked
from test_config import CONFIG_DIR, environment


def stub_poll(poller: LivePoll, name: str, **kwargs: Any) -> AsyncMock:
    """仅替换本测试实例已有的异步方法。"""
    method = AsyncMock(spec=getattr(poller, name), **kwargs)
    setattr(poller, name, method)
    return method


def test_auto_configuration(tmp_path: Path) -> None:
    env = environment(tmp_path)
    env.update(FININTEL_CAPTURE_ENABLED="true", FININTEL_MODE="auto_record")
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.API, config_dir=CONFIG_DIR, environment=env)
    del env["FININTEL_SESSION_KEY_FILE"], env["FININTEL_PROVIDER_KEY_FILE"]
    env.update(
        FININTEL_PLATFORM_KEY_FILE=str(tmp_path / "platform"),
        FININTEL_COLLECTOR_DB_PASSWORD_FILE=str(tmp_path / "db"),
    )
    settings = load_effective_settings(role=Role.COLLECTOR, config_dir=CONFIG_DIR, environment=env)
    assert settings.runtime.capture_enabled
    assert not settings.runtime.paid_calls_enabled
    reviewed = load_effective_settings(
        role=Role.COLLECTOR,
        config_dir=CONFIG_DIR,
        environment={**env, "AUTO_RECORD_REVIEW_REDIRECT_RUN": str(uuid4())},
    )
    assert reviewed.runtime == settings.runtime
    for k, v in [
        ("BILI_REVIEW_REDIRECT_RUN", str(uuid4())),
        ("BILI_TRIAL_SESSION", str(uuid4())),
        ("FININTEL_CAPTURE_ENABLED", "false"),
        ("FININTEL_PAID_CALLS_ENABLED", "true"),
    ]:
        with pytest.raises(ConfigLoadError):
            load_effective_settings(
                role=Role.COLLECTOR, config_dir=CONFIG_DIR, environment={**env, k: v}
            )


def test_douyin_monitor_uses_verified_enter_for_fast_first_media() -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {
            "user": {"sec_uid": "sec-fixture"},
            "data": [
                {
                    "id_str": "789",
                    "status": 2,
                    "title": " 快速开播 ",
                    "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
                    "stream_url": {
                        "flv_pull_url": {
                            "SD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=1"
                        }
                    },
                }
            ],
        },
    }
    reader = Mock()
    reader.douyin_status = AsyncMock(
        return_value={
            "status_code": 0,
            "data": [{"user_live": [{"user_id": "12345", "live_status": 1, "room_id": "789"}]}],
        }
    )
    reader.douyin_enter = AsyncMock(return_value=payload)
    reader.douyin_reflow = AsyncMock(side_effect=AssertionError("不应等待 reflow"))
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    assert poller.period == 5.0
    stub_poll(poller, "current")
    old_room = stub_poll(poller, "_old_room", return_value=False)
    result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))
    assert result.status == "LIVE"
    assert result.provider_room_id == "789"
    assert result.binding == "123"
    assert result.title == "快速开播"
    assert result.source is payload
    assert result.source_kind == "enter"
    reader.douyin_status.assert_not_awaited()

    # 状态已 LIVE 而 enter 未就绪时不复验 enter，立即回到原 reflow 门禁。
    reader.douyin_enter = AsyncMock(side_effect=PreflightBlocked("ENTER_NOT_LIVE"))
    reflow_payload = {
        "status_code": 0,
        "data": {
            "room": {
                "id_str": "789",
                "status": 2,
                "title": "原回退",
                "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
            }
        },
    }
    reader.douyin_reflow = AsyncMock(return_value=reflow_payload)
    fallback = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))
    assert fallback.source_kind == "reflow"
    assert reader.douyin_enter.await_count == 1
    assert reader.douyin_reflow.await_count == 1

    # 已结束的旧房间即使 enter 仍返回 LIVE，也应走当前 UID/reflow。
    reader.douyin_enter = AsyncMock(return_value=payload)
    old_room.return_value = True
    reader.douyin_reflow.reset_mock()
    fallback = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))
    assert fallback.source_kind == "reflow"
    reader.douyin_reflow.assert_awaited_once()

    # 主播/房间明确冲突同样一次拒绝后立即回退。
    reader.douyin_enter = AsyncMock(side_effect=PreflightBlocked("ENTER_ANCHOR_MISMATCH"))
    reader.douyin_reflow.reset_mock()
    fallback = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))
    assert fallback.source_kind == "reflow"
    assert reader.douyin_enter.await_count == 1
    assert reader.douyin_reflow.await_count == 1


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_live_monitors_share_five_second_period(platform: Any) -> None:
    poller = LivePoll(Mock(), Mock(), Mock(), platform)
    assert poller.period == 5.0


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_limit_without_retry_after_persists_bounded_jitter(platform: Platform) -> None:
    """AT-055：用抖动的两端值验证无明确期限时的实际写回，不靠随机抽样。"""

    async def exercise() -> None:
        account = PlatformAccount(
            id=uuid4(), platform=platform, live_enabled=True, room_binding_revision=1
        )
        cursor = Mock(cursor_data={"revision": 1}, state="LIVE", next_poll_at=None)
        db = Mock()
        db.get = AsyncMock(
            side_effect=lambda model, *args, **kwargs: (
                account if model is PlatformAccount else Mock(active=True, archived_at=None)
            )
        )
        db.scalar = AsyncMock(return_value=cursor)
        db.begin.return_value = AsyncMock()
        database = Mock()
        database.session.return_value = AsyncMock()
        database.session.return_value.__aenter__.return_value = db
        poller = LivePoll(database, Mock(), Mock(), platform)
        now = datetime.now(UTC)
        with (
            patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock,
            patch("finintel.collection.live_poll.observe_session", AsyncMock(return_value={})),
            patch(
                "finintel.collection.live_poll.random.uniform", side_effect=[0.9, 1.1] * 3
            ) as draw,
        ):
            for count, seconds in enumerate((9, 22, 36, 88, 144, 176), 1):
                clock.now.return_value = now
                await poller.capture_limited(account, None)
                draw.assert_called_with(0.9, 1.1)
                assert cursor.state == "UNKNOWN"
                assert cursor.cursor_data["reason"] == "LIMITED"
                assert cursor.cursor_data["errors"] == count
                assert cursor.next_poll_at == now + timedelta(seconds=seconds)
                now = cursor.next_poll_at
            assert draw.call_count == 6
            clock.now.return_value = now
            await poller.capture_limited(account, 900)
            assert cursor.next_poll_at == now + timedelta(seconds=900)

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_overdue_monitors_resume_in_batches_without_replaying_missed_rounds(
    platform: Platform,
) -> None:
    """AT-053/055：七个逾期目标只补查一次，按旧到新逐批恢复。"""

    async def exercise() -> None:
        now = datetime.now(UTC)
        accounts = [
            PlatformAccount(id=uuid4(), platform=platform, room_binding_revision=1)
            for _ in range(7)
        ]
        cursors = {
            account.id: Mock(
                cursor_data={"revision": 1}, next_poll_at=now - timedelta(seconds=120 - offset)
            )
            for offset, account in enumerate(accounts)
        }
        rows = Mock()
        rows.all.return_value = [(a, cursors[a.id]) for a in reversed(accounts)]
        db = Mock(execute=AsyncMock(return_value=rows), scalar=AsyncMock(return_value=uuid4()))
        database = Mock()
        database.session.return_value = AsyncMock()
        database.session.return_value.__aenter__.return_value = db
        starts: list[tuple[datetime, PlatformAccount]] = []

        async def probe(account: PlatformAccount) -> None:
            starts.append((now, account))
            cursors[account.id].next_poll_at = now + timedelta(seconds=5)

        with patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock:
            async with asyncio.TaskGroup() as group:
                poller = LivePoll(database, Mock(), Mock(), platform, background=group)
                stub_poll(poller, "_poll", side_effect=probe)
                clock.now.return_value = now
                await poller.tick()
                assert not poller.poll_tasks
                db.scalar.return_value = None
                for count in (2, 2, 2, 1):
                    clock.now.return_value = now
                    wait = await poller.tick()
                    assert len(poller.poll_tasks) == count
                    await asyncio.gather(*poller.poll_tasks.values())
                    assert sum(start == now for start, _ in starts) == count
                    assert wait == 1
                    now += timedelta(seconds=wait)
                clock.now.return_value = now
                await poller.tick()
                assert not poller.poll_tasks
                assert [account for _, account in starts] == accounts

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_due_accounts_poll_independently_with_bounded_concurrency(platform: Any) -> None:
    async def exercise() -> None:
        accounts = [PlatformAccount(id=uuid4(), platform=platform) for _ in range(3)]
        db = Mock()
        result = Mock()
        result.all.return_value = [(account, None) for account in accounts]
        db.execute = AsyncMock(return_value=result)
        db.scalar = AsyncMock(return_value=None)

        @asynccontextmanager
        async def session() -> AsyncIterator[Mock]:
            yield db

        database = Mock()
        database.session = session
        entered = [asyncio.Event() for _ in accounts]
        release = [asyncio.Event() for _ in accounts]

        async with asyncio.TaskGroup() as group:
            poller = LivePoll(database, Mock(), Mock(), platform, background=group)

            async def probe(account: PlatformAccount) -> None:
                index = accounts.index(account)
                entered[index].set()
                await release[index].wait()

            stub_poll(poller, "_poll", side_effect=probe)
            await poller.tick()
            await asyncio.wait_for(entered[0].wait(), timeout=1)
            await asyncio.wait_for(entered[1].wait(), timeout=1)
            assert not entered[2].is_set()
            await poller.tick()
            assert len(poller.poll_tasks) == 2
            release[1].set()
            await poller.poll_tasks[accounts[1].id]
            # 已完成账号下一轮尚未到期，只调度另一待处理账号。
            result.all.return_value = [(accounts[0], None), (accounts[2], None)]
            await poller.tick()
            await asyncio.wait_for(entered[2].wait(), timeout=1)
            assert not release[0].is_set()
            release[0].set()
            release[2].set()

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("blocked", [False, True])
def test_eof_recheck_uses_same_poll_gate_and_deduplicates(platform: Any, blocked: bool) -> None:
    async def exercise() -> None:
        account = PlatformAccount(id=uuid4(), platform=platform, room_binding_revision=1)
        session_id = uuid4()
        now = datetime.now(UTC)
        cursor = Mock()
        cursor.state = "LIVE"
        cursor.cursor_data = {"session_id": str(session_id), "revision": 1}
        cursor.last_success_at = now - timedelta(seconds=1)
        db = Mock()
        db.scalar = AsyncMock(side_effect=[cursor, uuid4() if blocked else None])

        @asynccontextmanager
        async def session() -> AsyncIterator[Mock]:
            yield db

        database = Mock()
        database.session = session
        async with asyncio.TaskGroup() as group:
            poller = LivePoll(database, Mock(), Mock(), platform, background=group)
            poller.captures[session_id] = group.create_task(asyncio.sleep(0))
            poll = stub_poll(poller, "_poll")
            await poller.recheck_capture(account, session_id, now)
            if blocked:
                poll.assert_not_awaited()
            else:
                poll.assert_awaited_once_with(account)
                await poller.recheck_capture(account, session_id, now)
                poll.assert_awaited_once_with(account)

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_eof_recheck_runs_when_monitor_is_unknown(platform: Any) -> None:
    async def exercise() -> None:
        account = PlatformAccount(id=uuid4(), platform=platform, room_binding_revision=1)
        session_id = uuid4()
        now = datetime.now(UTC)
        cursor = Mock()
        cursor.state = "UNKNOWN"
        cursor.cursor_data = {"session_id": str(session_id), "revision": 1}
        cursor.last_success_at = now - timedelta(seconds=1)
        db = Mock()
        db.scalar = AsyncMock(side_effect=[cursor, None])

        @asynccontextmanager
        async def session() -> AsyncIterator[Mock]:
            yield db

        database = Mock()
        database.session = session
        async with asyncio.TaskGroup() as group:
            poller = LivePoll(database, Mock(), Mock(), platform, background=group)
            poller.captures[session_id] = group.create_task(asyncio.sleep(0))
            poll = stub_poll(poller, "_poll")
            await poller.recheck_capture(account, session_id, now)
            poll.assert_awaited_once_with(account)

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_eof_recheck_is_not_blocked_by_probe_before_this_eof(platform: Any) -> None:
    async def exercise() -> None:
        account = PlatformAccount(id=uuid4(), platform=platform, room_binding_revision=1)
        session_id = uuid4()
        eof = datetime.now(UTC)
        cursor = Mock()
        cursor.state = "LIVE"
        cursor.cursor_data = {"session_id": str(session_id), "revision": 1}
        cursor.last_success_at = eof - timedelta(seconds=1)
        db = Mock()
        db.scalar = AsyncMock(side_effect=[cursor, None, cursor, None])

        @asynccontextmanager
        async def session() -> AsyncIterator[Mock]:
            yield db

        database = Mock()
        database.session = session
        async with asyncio.TaskGroup() as group:
            poller = LivePoll(database, Mock(), Mock(), platform, background=group)
            poller.captures[session_id] = group.create_task(asyncio.sleep(0))
            poll = stub_poll(poller, "_poll")
            poller.capture_rechecks[session_id] = eof - timedelta(seconds=1)
            await poller.recheck_capture(account, session_id, eof)
            poll.assert_awaited_once_with(account)

    asyncio.run(exercise())


def test_bilibili_monitor_hands_verified_response_to_same_capture_in_memory() -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "bilibili"
    account.external_uid = "260295435"
    account.room_id = "8877477"
    account.web_rid = None
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 12
    payload: dict[str, object] = {
        "code": 0,
        "data": {
            "uid": "260295435",
            "room_id": "8877477",
            "live_status": 1,
            "title": "B站快速交接",
            "stream_url": "memory-only-secret-token",
        },
    }
    reader = Mock()
    reader.play_status = AsyncMock(return_value=payload)
    reader.bilibili_room = AsyncMock(side_effect=AssertionError("已有标题不应额外请求"))
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "bilibili")
    stub_poll(poller, "current")
    result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))

    assert result.status == "LIVE"
    assert result.binding == "8877477"
    assert result.title == "B站快速交接"
    assert result.source is payload
    assert result.source_kind == "bili_play_info"
    assert "memory-only-secret-token" not in repr(result)
    reader.bilibili_room.assert_not_awaited()


@pytest.mark.parametrize(
    "failure",
    [
        "slow",
        "temporary",
        "limited",
        "verify",
        "wrong_owner",
        "both_failed",
        "conflicting",
        "timeout",
    ],
)
def test_bilibili_monitor_uses_independent_room_probe_only_for_slow_or_temporary_read(
    failure: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        account = Mock(spec=PlatformAccount)
        account.platform = "bilibili"
        account.external_uid = "260295435"
        account.room_id = "8877477"
        account.room_binding_state = "VERIFIED"
        cancelled = asyncio.Event()
        alternate_ready = asyncio.Event()

        async def play(*_: object) -> dict[str, object]:
            if failure == "limited":
                raise Limited("60")
            if failure == "verify":
                raise VerificationStopped
            if failure == "conflicting":
                await alternate_ready.wait()
                return {
                    "code": 0,
                    "data": {"uid": "260295435", "room_id": "8877477", "live_status": 1},
                }
            if failure in ("slow", "timeout"):
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            raise PollTemporary("NO_RESPONSE")

        async def room(*_: object) -> dict[str, object]:
            if failure in ("both_failed", "timeout"):
                raise PollTemporary("NETWORK_INTERRUPTED")
            alternate_ready.set()
            return {
                "code": 0,
                "data": {
                    "uid": "999" if failure == "wrong_owner" else "260295435",
                    "room_id": "8877477",
                    "live_status": 0 if failure == "conflicting" else 1,
                },
            }

        async def request(
            platform: Platform, lease: SessionLease, operation: Any, *, guard: Any = None
        ) -> object:
            return await operation(b"fixture")

        reader = Mock()
        reader.play_status = AsyncMock(side_effect=play)
        reader.bilibili_room = AsyncMock(side_effect=room)
        sessions = Mock()
        sessions.request = AsyncMock(side_effect=request)
        poller = LivePoll(Mock(), sessions, reader, "bilibili")
        stub_poll(poller, "current")
        with (
            patch("finintel.collection.live_poll.BILIBILI_DISCOVERY_HEDGE", 0.001),
            patch("finintel.collection.live_poll.LIVE_PROBE_TIMEOUT", 0.03),
        ):
            if failure in ("limited", "verify"):
                with pytest.raises(Limited if failure == "limited" else VerificationStopped):
                    await poller.observe(account, Mock(spec=SessionLease))
                reader.bilibili_room.assert_not_awaited()
            else:
                result = await asyncio.wait_for(
                    poller.observe(account, Mock(spec=SessionLease)), timeout=1
                )
                reader.bilibili_room.assert_awaited_once()
                if failure in ("slow", "temporary"):
                    assert result.status == "LIVE"
                    assert result.source is None
                    if failure == "slow":
                        assert cancelled.is_set()
                else:
                    assert result.status == "UNKNOWN"
                    if failure in ("both_failed", "timeout"):
                        assert "primary=NO_RESPONSE fallback=NETWORK_INTERRUPTED" in caplog.text
                    assert (
                        result.error
                        == {
                            "wrong_owner": "TARGET_MISMATCH",
                            "both_failed": "NO_RESPONSE",
                            "conflicting": "OFFLINE_UNCONFIRMED",
                            "timeout": "NO_RESPONSE",
                        }[failure]
                    )

    asyncio.run(exercise())


def test_bilibili_optional_title_lookup_never_delays_first_capture() -> None:
    account = Mock(spec=PlatformAccount)
    account.id = uuid4()
    account.platform = "bilibili"
    account.external_uid = "260295435"
    account.room_id = "8877477"
    account.web_rid = None
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 12
    payload: dict[str, object] = {
        "code": 0,
        "data": {"uid": "260295435", "room_id": "8877477", "live_status": 1},
    }
    metadata: dict[str, object] = {
        "code": 0,
        "data": {
            "uid": "260295435",
            "room_id": "8877477",
            "live_status": 1,
            "title": "录制中补取标题",
        },
    }
    reader = Mock()
    reader.play_status = AsyncMock(return_value=payload)
    reader.bilibili_room = AsyncMock(return_value=metadata)
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    db = Mock()
    db_session = Mock()
    db_session.execute = AsyncMock(
        side_effect=[
            Mock(one_or_none=Mock(return_value=None)),
            Mock(one_or_none=Mock(return_value=(None, uuid4()))),
            Mock(one_or_none=Mock(return_value=(None, uuid4()))),
        ]
    )
    context = Mock()
    context.__aenter__ = AsyncMock(return_value=db_session)
    context.__aexit__ = AsyncMock(return_value=False)
    db.session.return_value = context
    poller = LivePoll(db, sessions, reader, "bilibili")
    stub_poll(poller, "current")
    lease = Mock(spec=SessionLease)

    # 首次发现只依赖已经取得的官方状态，立即把 LIVE 响应交给建场和录制。
    first = asyncio.run(poller.observe(account, lease))
    assert first.status == "LIVE"
    assert first.title is None
    assert first.source is payload
    assert first.source_kind == "bili_play_info"
    reader.bilibili_room.assert_not_awaited()

    # 缩短整轮剩余时限模拟慢探测。剩余不足时延后标题，不损失有效的 LIVE。
    with patch("finintel.collection.live_poll.REGULAR_POLL_TIMEOUT", 5):
        slow = asyncio.run(poller.observe(account, lease))
    assert slow.status == "LIVE"
    assert slow.source is payload
    reader.bilibili_room.assert_not_awaited()

    # 场次已存在且媒体正在写入后，下一轮再补取可选标题，不影响同场录制。
    second = asyncio.run(poller.observe(account, lease))
    assert second.status == "LIVE"
    assert second.title == "录制中补取标题"
    assert second.source is payload
    reader.bilibili_room.assert_awaited_once_with("8877477", b"fixture")


@pytest.mark.parametrize("status", [408, 500, 502, 503, 504])
def test_shared_temporary_http_statuses_have_fixed_categories(status: int) -> None:
    error = temporary_http_error(status)
    assert error is not None
    assert error.reason == ("NETWORK_INTERRUPTED" if status == 408 else "SERVER_ERROR")


@pytest.mark.parametrize("status", [200, 400, 401, 403, 404, 410, 412, 429, 501])
def test_shared_temporary_http_statuses_exclude_terminal_and_permission(status: int) -> None:
    assert temporary_http_error(status) is None


def test_douyin_verified_enter_discovers_live_before_uid_status(
    caplog: pytest.LogCaptureFixture,
) -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7
    enter_payload: dict[str, object] = {
        "status_code": 0,
        "data": {
            "user": {"sec_uid": "sec-fixture"},
            "data": [
                {
                    "id_str": "789",
                    "status": 2,
                    "title": "房间先确认开播",
                    "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
                    "stream_url": {
                        "flv_pull_url": {
                            "SD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=1"
                        }
                    },
                }
            ],
        },
    }
    reader = Mock()
    reader.douyin_status = AsyncMock(
        return_value={
            "status_code": 0,
            "data": [{"user_live": [{"user_id": "12345", "live_status": 0}]}],
        }
    )
    reader.douyin_enter = AsyncMock(return_value=enter_payload)
    reader.douyin_reflow = AsyncMock(side_effect=AssertionError("无需回退 reflow"))
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    stub_poll(poller, "current")
    stub_poll(poller, "_old_room", return_value=False)

    with caplog.at_level("WARNING"):
        result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))

    assert result.status == "LIVE"
    assert result.provider_room_id == "789"
    assert result.binding == "123"
    assert result.title == "房间先确认开播"
    assert result.source is enter_payload
    assert result.source_kind == "enter"
    reader.douyin_status.assert_not_awaited()
    reader.douyin_enter.assert_awaited_once_with("123", b"fixture")
    reader.douyin_reflow.assert_not_awaited()
    assert caplog.messages == ["直播监控 enter 独立发现 LIVE 数字状态=未请求"]


def test_slow_enter_does_not_delay_independent_uid_and_new_room_discovery() -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7
    cancelled = False

    async def slow_enter(*args: object) -> object:
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
            raise AssertionError("慢请求应被取消")
        finally:
            cancelled = True

    reader = Mock()
    reader.douyin_enter = AsyncMock(side_effect=slow_enter)
    reader.douyin_status = AsyncMock(
        return_value={
            "status_code": 0,
            "data": [{"user_live": [{"user_id": "12345", "live_status": 1, "room_id": "789"}]}],
        }
    )
    reader.douyin_reflow = AsyncMock(
        return_value={
            "status_code": 0,
            "data": {
                "room": {
                    "id_str": "789",
                    "status": 2,
                    "owner": {"sec_uid": "sec-fixture", "web_rid": "124"},
                }
            },
        }
    )
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    stub_poll(poller, "current")
    stub_poll(poller, "_old_room", return_value=False)
    with patch("finintel.collection.live_poll.DOUYIN_DISCOVERY_HEDGE", 0.01):
        result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))
    assert result.status == "LIVE"
    assert result.binding == "124"
    assert result.provider_room_id == "789"
    assert result.source_kind == "reflow"
    reader.douyin_reflow.assert_awaited_once_with("789", "sec-fixture", b"fixture")
    assert cancelled


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (PreflightBlocked("ENTER_NOT_LIVE"), "ENTER_NOT_LIVE"),
        (PreflightBlocked("ENTER_ANCHOR_MISMATCH"), "ENTER_ANCHOR_MISMATCH"),
        (PreflightBlocked("FLV_UNAVAILABLE"), "FLV_UNAVAILABLE"),
    ],
    ids=["not-live", "anchor-mismatch", "media-not-ready"],
)
def test_douyin_unconfirmed_offline_keeps_probe_failure_and_logs_transition_once(
    failure: Exception, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7
    reader = Mock()
    reader.douyin_status = AsyncMock(
        return_value={
            "status_code": 0,
            "data": [{"user_live": [{"user_id": "12345", "live_status": 0}]}],
        }
    )
    reader.douyin_enter = AsyncMock(side_effect=failure)
    reader.douyin_reflow = AsyncMock(side_effect=AssertionError("未确认 LIVE 不应请求 reflow"))
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    stub_poll(poller, "current")

    with caplog.at_level("WARNING"):
        result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))
        again = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))

    assert result.status == "UNKNOWN"
    assert result.error == "OFFLINE_UNCONFIRMED"
    assert again.status == "UNKNOWN"
    assert enter_failure_code(failure) == reason
    assert reader.douyin_status.await_count == 2
    assert reader.douyin_enter.await_count == 2
    reader.douyin_reflow.assert_not_awaited()
    assert caplog.messages == [f"直播监控 enter 离线探测未确认 reason={reason}"]


@pytest.mark.parametrize(
    ("room_status", "expected"), [(2, "LIVE"), (4, "OFFLINE"), (None, "UNKNOWN")]
)
def test_tracked_douyin_offline_requires_independent_room_evidence(
    room_status: int | None, expected: str
) -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7
    reader = Mock()
    reader.douyin_status = AsyncMock(return_value={"status_code": 0, "data": [{"user_live": []}]})
    reader.douyin_enter = AsyncMock(side_effect=EnterUnavailable("ENTER_NOT_SENT"))
    reader.douyin_reflow = AsyncMock(
        return_value={
            "status_code": 0,
            "data": {
                "room": {
                    "id": "789",
                    "status": room_status,
                    "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
                }
            },
        }
    )
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    stub_poll(poller, "current")
    poller.confirmed[account.id] = (7, "789")
    result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))
    assert result.status == expected
    reader.douyin_reflow.assert_awaited_once_with("789", "sec-fixture", b"fixture")
    if expected == "UNKNOWN":
        assert result.error == "OFFLINE_UNCONFIRMED"
    elif expected == "LIVE":
        assert result.provider_room_id == "789"


@pytest.mark.parametrize(("status", "expected"), [(2, "LIVE"), (4, "OFFLINE")])
def test_douyin_enter_room_status_independent_of_media_candidates(
    status: int, expected: str
) -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7
    reader = Mock()
    room = {
        "id_str": "789",
        "status": status,
        "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
    }
    payload = {"status_code": 0, "data": {"data": [room]}}
    reader.douyin_enter = AsyncMock(return_value=payload)
    reader.douyin_status = AsyncMock(return_value={"status_code": 0, "data": [{"user_live": []}]})
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    stub_poll(poller, "current")
    stub_poll(poller, "_old_room", return_value=False)
    result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))
    assert result.status == expected
    if status == 2:
        assert result.source is payload
        assert result.provider_room_id == "789"
        poller.confirmed[account.id] = (7, "789")
        assert asyncio.run(poller.observe(account, Mock(spec=SessionLease))).status == "LIVE"
        assert reader.douyin_enter.await_count == 2
        reader.douyin_status.assert_not_awaited()
    else:
        reader.douyin_status.assert_awaited_once_with("12345", b"fixture")


def test_douyin_enter_live_rejects_conflicting_room_id_fields() -> None:
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {
            "user": {"sec_uid": "sec-fixture"},
            "data": [
                {
                    "id": "789",
                    "id_str": "790",
                    "status": 2,
                    "title": "歧义房间",
                    "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
                    "stream_url": {
                        "flv_pull_url": {
                            "SD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=1"
                        }
                    },
                }
            ],
        },
    }
    with pytest.raises(PreflightBlocked, match=r"^ENTER_ROOM_INVALID$"):
        douyin_enter_live(payload, "sec-fixture", "123", automatic=True)


def test_douyin_live_status_and_enter_room_conflict_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7

    def enter(room: str) -> dict[str, object]:
        return {
            "status_code": 0,
            "data": {
                "user": {"sec_uid": "sec-fixture"},
                "data": [
                    {
                        "id_str": room,
                        "status": 2,
                        "title": "房间接口",
                        "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
                        "stream_url": {
                            "flv_pull_url": {
                                "SD1": "https://pull-flv-f26.douyinliving.com/live/test.flv?fixture=1"
                            }
                        },
                    }
                ],
            },
        }

    reader = Mock()
    reader.douyin_status = AsyncMock(
        return_value={
            "status_code": 0,
            "data": [{"user_live": [{"user_id": "12345", "live_status": 1, "room_id": "789"}]}],
        }
    )
    reader.douyin_enter = AsyncMock(return_value=enter("987"))
    reader.douyin_reflow = AsyncMock(
        return_value={
            "status_code": 0,
            "data": {
                "room": {
                    "id_str": "789",
                    "status": 2,
                    "title": "reflow 核验",
                    "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
                }
            },
        }
    )
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    stub_poll(poller, "current")
    poller.confirmed[account.id] = (account.room_binding_revision, "555")

    with caplog.at_level("WARNING"):
        result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))

    assert result.status == "LIVE"
    assert result.provider_room_id == "789"
    assert result.source_kind == "reflow"
    reader.douyin_enter.assert_awaited_once()
    reader.douyin_reflow.assert_awaited_once()
    assert caplog.messages == ["直播监控 enter 未确认 reason=ENTER_ROOM_MISMATCH，立即回退 reflow"]


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (PreflightBlocked("ENTER_NOT_LIVE"), "ENTER_NOT_LIVE"),
        (PreflightBlocked("ROOM_UNAVAILABLE"), "ROOM_UNAVAILABLE"),
        (PreflightBlocked("ENTER_STREAM_MISSING"), "ENTER_STREAM_MISSING"),
        (PreflightBlocked("FLV_UNAVAILABLE"), "FLV_UNAVAILABLE"),
        (EnterUnavailable("ENTER_NAV_TIMEOUT"), "ENTER_NAV_TIMEOUT"),
        (PollTemporary("SERVER_ERROR"), "SERVER_ERROR"),
        (EnterUnavailable("ENTER_REJECTED"), "ENTER_REJECTED"),
        (OSError("https://private.invalid/live.flv?token=do-not-log"), "OSError"),
        (ValueError("响应正文含 token=do-not-log"), "INVALID_RESPONSE"),
    ],
    ids=[
        "not-live-yet",
        "room",
        "stream",
        "flv",
        "enter-nav-timeout",
        "poll-server-error",
        "rejected",
        "os-error",
        "value-error",
    ],
)
def test_douyin_fast_enter_failure_falls_back_once_without_leaking_error(
    failure: Exception, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7
    reader = Mock()
    reader.douyin_status = AsyncMock(
        return_value={
            "status_code": 0,
            "data": [{"user_live": [{"user_id": "12345", "live_status": 1, "room_id": "789"}]}],
        }
    )
    reader.douyin_enter = AsyncMock(side_effect=failure)
    reader.douyin_reflow = AsyncMock(
        return_value={
            "status_code": 0,
            "data": {
                "room": {
                    "id_str": "789",
                    "status": 2,
                    "title": "原回退",
                    "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
                }
            },
        }
    )
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    stub_poll(poller, "current")

    with caplog.at_level("WARNING"):
        result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))

    assert result.status == "LIVE"
    assert result.source_kind == "reflow"
    assert reader.douyin_enter.await_count == 1
    assert reader.douyin_reflow.await_count == 1
    assert caplog.messages == [f"直播监控 enter 未确认 reason={reason}，立即回退 reflow"]
    assert enter_failure_code(failure) == reason
    assert "do-not-log" not in caplog.text


@pytest.mark.parametrize(
    "pause",
    [
        Limited("17"),
        VerificationStopped("敏感验证说明"),
    ],
    ids=["rate-limited", "verification-required"],
)
@pytest.mark.parametrize(
    "status_live",
    [True, False],
    ids=["uid-live", "uid-offline"],
)
def test_douyin_fast_enter_propagates_rate_limit_and_verification(
    pause: Exception, status_live: bool, caplog: pytest.LogCaptureFixture
) -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7
    reader = Mock()
    reader.douyin_status = AsyncMock(
        return_value={
            "status_code": 0,
            "data": [
                {
                    "user_live": [
                        {
                            "user_id": "12345",
                            "live_status": int(status_live),
                            **({"room_id": "789"} if status_live else {}),
                        }
                    ]
                }
            ],
        }
    )
    reader.douyin_enter = AsyncMock(side_effect=pause)
    reader.douyin_reflow = AsyncMock(side_effect=AssertionError("暂停信号不得回退 reflow"))
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        if guard:
            await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    stub_poll(poller, "current")
    sleeper = AsyncMock()

    with (
        patch("finintel.collection.live_poll.asyncio.sleep", sleeper),
        caplog.at_level("WARNING"),
        pytest.raises(type(pause)) as caught,
    ):
        asyncio.run(poller.observe(account, Mock(spec=SessionLease)))

    assert caught.value is pause
    assert reader.douyin_enter.await_count == 1
    reader.douyin_reflow.assert_not_awaited()
    sleeper.assert_not_awaited()
    assert "敏感验证说明" not in caplog.text


@pytest.mark.parametrize(
    "change",
    [
        {"id_str": "987"},
        {"id": 987},
        {"status": 4},
        {"owner": {"sec_uid": "other"}},
        {"owner": {"sec_uid": "fixture", "web_rid": "456"}},
        {"is_paid": True},
        {"stream_url": {"drm": True}},
        {
            "stream_url": {
                "flv_pull_url": {"SD1": "https://pull-flv-x.douyincdn.com:8443/live/a.flv?x=1"}
            }
        },
    ],
)
def test_douyin_guard(change: dict[str, Any]) -> None:
    url = "https://pull-flv-x.douyincdn.com/live/a.flv?x=1"
    room = {
        "status": 2,
        "owner": {"sec_uid": "fixture"},
        "id_str": "789",
        "stream_url": {"flv_pull_url": {"SD1": url}},
    }
    payload: dict[str, object] = {"status_code": 0, "data": {"data": [room]}}
    assert douyin_flv(payload, "fixture", "789", "123") == url
    assert media_host(url) == "pull-flv-x.douyincdn.com"
    room.update(change)
    with pytest.raises(PreflightBlocked):
        douyin_flv(payload, "fixture", "789", "123")


@pytest.mark.parametrize(
    ("user", "owner", "failure"),
    [
        ({"sec_uid": "fixture"}, None, ""),
        ({"sec_uid": "fixture"}, {"web_rid": 123}, ""),
        ({"sec_uid": "fixture"}, {"sec_uid": ""}, ""),
        ({"sec_uid": "fixture"}, {"sec_uid": "fixture"}, ""),
        ({"nickname": "fixture"}, {"sec_uid": "fixture"}, ""),
        ({"nickname": "fixture"}, None, "ENTER_ANCHOR_MISSING"),
        ({"sec_uid": ""}, {}, "ENTER_ANCHOR_MISSING"),
        ({"sec_uid": "fixture"}, {"sec_uid": "other"}, "ENTER_ANCHOR_MISMATCH"),
        ({"sec_uid": "other"}, {"sec_uid": "fixture"}, "ENTER_ANCHOR_MISMATCH"),
        ({"sec_uid": "fixture"}, {"web_rid": "999"}, "ENTER_BINDING_MISMATCH"),
        ({"sec_uid": "fixture", "web_rid": 999}, None, "ENTER_BINDING_MISMATCH"),
        ({"sec_uid": "fixture"}, [], "ENTER_ANCHOR_INVALID"),
        (False, {"sec_uid": "fixture"}, "ENTER_ANCHOR_INVALID"),
    ],
)
def test_enter_anchor_sources(user: object, owner: object, failure: str) -> None:
    url = "https://pull-flv-x.douyincdn.com/live/a.flv?fixture=1"
    room: dict[str, object] = {
        "status": 2,
        "id": 789,
        "id_str": "789",
        "stream_url": {"flv_pull_url": {"HD1": url}},
    }
    if owner is not None:
        room["owner"] = owner
    payload: dict[str, object] = {"status_code": 0, "data": {"user": user, "data": [room]}}
    if failure:
        with pytest.raises(PreflightBlocked, match=f"^{failure}$"):
            douyin_flv(payload, "fixture", "789", "123")
    else:
        assert douyin_flv(payload, "fixture", "789", "123") == url


@pytest.mark.parametrize(
    ("change", "failure"),
    [
        ({"id": 788}, "ENTER_ROOM_INVALID"),
        ({"id_str": "788"}, "ENTER_ROOM_MISMATCH"),
        ({"status": True}, "ENTER_STATUS_INVALID"),
        ({"status": 4}, "ENTER_NOT_LIVE"),
        ({"is_private": True}, "ACCESS_UNAVAILABLE"),
        ({"stream_url": None}, "ENTER_STREAM_MISSING"),
    ],
)
def test_enter_diagnostics(change: dict[str, object], failure: str) -> None:
    room = {"id_str": "789", "status": 2, "stream_url": {}, **change}
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {"user": {"sec_uid": "fixture"}, "data": [room]},
    }
    with pytest.raises(PreflightBlocked, match=f"^{failure}$"):
        douyin_flv(payload, "fixture", "789", "123")


def test_enter_https_upgrade_preserves_signed_bytes_and_deduplicates() -> None:
    raw = "http://pull-flv-x.douyincdn.com/live/a.flv?b=%2F&a=http://x/&b=2"
    secure = "https://" + raw[7:]
    other = "https://pull-flv-y.douyinliving.com/live/b.flv?q=1"
    main = {"flv": raw}
    urls = {"SD1": raw, "SD2": secure, "HD1": other}
    stream = {
        "flv_pull_url": urls,
        "live_core_sdk_data": {"pull_data": {"stream_data": {"data": {"sd": {"main": main}}}}},
    }
    room = {"status": 2, "id_str": "789", "stream_url": stream}
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {"user": {"sec_uid": "fixture"}, "data": [room]},
    }
    assert douyin_flv(payload, "fixture", "789", "123") == secure
    assert douyin_flv(payload, "fixture", "789", "123", attempt=1) == other
    urls.clear()
    assert douyin_flv(payload, "fixture", "789", "123") == secure
    for bad in (
        "http://127.0.0.1/live/a.flv?q=1",
        raw.replace(".com/", ".com:80/"),
        raw.replace("/live/", "/../"),
        raw.replace("http://pull", "http://user@pull"),
        raw + "#bad",
    ):
        main["flv"] = bad
        with pytest.raises(PreflightBlocked):
            douyin_flv(payload, "fixture", "789", "123")
    with pytest.raises(ValueError, match=r"官方 FLV|媒体地址"):
        media_host(raw, "douyin")


def test_douyin_review_is_bound_to_first_unstarted_run() -> None:
    from datetime import UTC, datetime, timedelta

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    run = RecordingRun(id=uuid4(), run_no=1, state="FAILED", ended_at=now - timedelta(minutes=10))
    base = {
        "auto_identity": "fixture",
        "continuous": True,
        "synthetic": False,
        "retry_policy": "douyin_enter_v1",
        "stop_reason": "PRECHECK",
        "reconnect_attempt": 0,
        "douyin_enter_failure": "FLV_UNAVAILABLE",
    }
    run.process_info = base
    assert automatic_retry(run, "fixture", now) is None
    assert automatic_retry(run, "fixture", now, reviewed_douyin=uuid4()) is None
    assert automatic_retry(run, "other", now, reviewed_douyin=run.id) is None
    retry = automatic_retry(run, "fixture", now, reviewed_douyin=run.id)
    assert retry
    assert retry.attempt == 1
    assert retry.reviewed_douyin == run.id
    for change in (
        {"manual_stop": True},
        {"media_requested": True},
        {"pid": 1},
        {"retry_policy": "bili_incident_v1"},
        {"reconnect_attempt": 1},
        {"douyin_enter_failure": "ENTER_ANCHOR_MISMATCH"},
    ):
        run.process_info = {**base, **change}
        assert automatic_retry(run, "fixture", now, reviewed_douyin=run.id) is None
    run.process_info = base
    run.run_no = 2
    assert automatic_retry(run, "fixture", now, reviewed_douyin=run.id) is None


def test_enter_interrupted_header_excludes_malformed_media() -> None:
    from finintel.recording.bili_trial import HEADER, _douyin_header

    async def check() -> None:
        for data in (b"", b"FLV", HEADER):
            reader = asyncio.StreamReader()
            reader.feed_data(data)
            reader.feed_eof()
            assert await _douyin_header(reader) == (data == HEADER)
        for data in (b"ERR", b"X" * len(HEADER)):
            reader = asyncio.StreamReader()
            reader.feed_data(data)
            reader.feed_eof()
            with pytest.raises(PreflightBlocked, match="FLV_HEADER"):
                await _douyin_header(reader)
        for error in (TimeoutError(), ConnectionResetError()):
            reader = asyncio.StreamReader()
            reader.set_exception(error)
            assert not await _douyin_header(reader)

    asyncio.run(check())


def test_enter_codec_hint_excludes_duplicate_hevc() -> None:
    host = "https://pull-flv-x.douyincdn.com/live/"
    shared = host + "a.flv?fixture=1"
    good = host + "b.flv?fixture=2&codec=avc1"
    urls = {"SD1": shared, "SD2": host + "c.flv?codec=h265", "HD1": good}
    main = {"flv": shared, "sdk_params": '{"VCodec":"HEVC"}'}
    stream = {
        "flv_pull_url": urls,
        "pull_datas": {"HD1": {"stream_data": {"data": {"origin": {"main": main}}}}},
    }
    room = {"status": 2, "id_str": "789", "stream_url": stream}
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {"user": {"sec_uid": "fixture"}, "data": [room]},
    }
    for attempt in range(4):
        assert douyin_flv(payload, "fixture", "789", "123", attempt=attempt) == good
    del urls["HD1"]
    with pytest.raises(PreflightBlocked, match=r"^ENTER_HEVC_ONLY$"):
        douyin_flv(payload, "fixture", "789", "123")


@pytest.mark.parametrize(
    "prefix",
    ["/live/", "//pull-flv-x.douyincdn.com/live/", "https://pull-flv-y.douyinliving.com/live/"],
)
def test_douyin_redirect_keeps_only_new_signature(prefix: str) -> None:
    location = prefix + "next.flv?fixture=2"
    reply = h11.Response(status_code=302, headers=[(b"location", location.encode())])
    url = _redirect(reply, "pull-flv-x.douyincdn.com", "douyin", path="/live/prev.flv")
    assert media_host(url, "douyin") in {"pull-flv-x.douyincdn.com", "pull-flv-y.douyinliving.com"}
    assert url.endswith("/live/next.flv?fixture=2")


@pytest.mark.parametrize(
    "location",
    [
        "https://127.0.0.1/live/test.flv?q=1",
        "http://pull-flv-x.douyincdn.com/live/a.flv?q=1",
        "/live/test.flv",
        "/live/../a.flv?q=1",
        "/live/a.m3u8?q=1",
    ],
)
def test_douyin_redirect_refuses_invalid_targets(location: str) -> None:
    reply = h11.Response(status_code=302, headers=[(b"location", location.encode())])
    with pytest.raises(RedirectRejected):
        _redirect(reply, "pull-flv-x.douyincdn.com", "douyin")


@pytest.mark.parametrize(
    "path",
    ["/live.1/a.flv", "/live/a~1.flv", "/live.1/a~1.flv"],
)
def test_douyin_trusted_redirect_accepts_unreserved_path_characters(path: str) -> None:
    secret = "secret-signature"
    reply = h11.Response(
        status_code=302,
        headers=[(b"location", f"{path}?token={secret}".encode())],
    )
    url = _redirect(
        reply,
        "pull-flv-x.douyincdn.com",
        "douyin",
        trusted_cdn=True,
    )
    assert url == f"https://pull-flv-x.douyincdn.com{path}?token={secret}"
    assert media_host(url, "douyin", trusted_cdn=True) == "pull-flv-x.douyincdn.com"
    with pytest.raises(ValueError, match="官方 FLV"):
        media_host(url, "douyin")


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("/live.1/a.flv", "PATH_DOT_INSIDE"),
        ("/live/a~1.flv", "PATH_TILDE"),
        ("/live.1/a~1.flv", "PATH_DOT_TILDE"),
        ("/live./a.flv", "PATH_DOT_EDGE"),
        ("/live/a.FLV", "PATH_SUFFIX_CASE"),
        ("/live/a$b.flv", "PATH_CHARACTER"),
    ],
)
def test_douyin_redirect_path_reason_is_specific_and_redacted(path: str, reason: str) -> None:
    secret = "secret-signature"
    reply = h11.Response(
        status_code=302,
        headers=[(b"location", f"{path}?token={secret}".encode())],
    )
    with pytest.raises(RedirectRejected, match=f"^{reason}$") as rejected:
        _redirect(
            reply,
            "pull-flv-x.douyincdn.com",
            "douyin",
        )
    assert str(rejected.value) == reason
    assert secret not in str(rejected.value)


@pytest.mark.parametrize(
    "path",
    [
        "/live/../a.flv",
        "/live/%2e%2e/a.flv",
        "/live./a.flv",
        "/live//a.flv",
        "/live/.hidden.flv",
        "/live/a..b.flv",
        "/live/a$b.flv",
        "/live/a.FLV",
    ],
)
def test_douyin_trusted_redirect_still_rejects_unsafe_paths(path: str) -> None:
    reply = h11.Response(
        status_code=302,
        headers=[(b"location", f"{path}?token=secret".encode())],
    )
    with pytest.raises(RedirectRejected) as rejected:
        _redirect(
            reply,
            "pull-flv-x.douyincdn.com",
            "douyin",
            trusted_cdn=True,
        )
    assert "secret" not in str(rejected.value)


def test_douyin_skips_expired_and_rejected_candidates() -> None:
    host = "https://pull-flv-x.douyincdn.com/live/"
    urls = {
        "SD1": host + "old.flv?expires=1000000000",
        "SD2": "https://other.invalid:8443/live/test.flv?q=1",
        "HD1": host + "ok.flv?fixture=1",
    }
    room = {
        "id_str": "789",
        "status": 2,
        "owner": {"sec_uid": "fixture", "web_rid": "123"},
        "stream_url": {"flv_pull_url": urls},
    }
    payload: dict[str, object] = {"status_code": 0, "data": {"data": [room]}}
    assert douyin_flv(payload, "fixture", "789", "123") == urls.pop("HD1")
    with pytest.raises(PreflightBlocked):
        douyin_flv(payload, "fixture", "789", "123")


def test_same_platform_parallel() -> None:
    async def run() -> None:
        sessions = Mock()
        lease = Mock(spec=SessionLease)
        sessions.acquire = AsyncMock(return_value=lease)
        sessions.store.active = AsyncMock(return_value=Mock())
        first, second = uuid4(), uuid4()
        callback = AsyncMock()
        async with asyncio.TaskGroup() as group:
            poller = LivePoll(
                Mock(), sessions, Mock(), "bilibili", background=group, on_live=callback
            )
            stub_poll(poller, "_hot_retry_delay", return_value=None)
            from unittest.mock import patch

            with (
                patch.object(poller, "current", AsyncMock()),
                patch.object(poller, "observe", AsyncMock(return_value=Observation("LIVE"))),
                patch.object(poller, "save", AsyncMock(side_effect=[first, second, first])),
            ):
                for _ in range(3):
                    await poller.poll(Mock(spec=PlatformAccount))
                assert set(poller.captures) == {first, second}
        assert callback.await_count == 2
        assert not poller.captures

    asyncio.run(run())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_hot_retry_exits_without_publishing_when_monitor_guard_changes(platform: Platform) -> None:
    async def run() -> None:
        account = PlatformAccount(id=uuid4(), platform=platform)
        callback = AsyncMock()
        async with asyncio.TaskGroup() as group:
            poll = LivePoll(Mock(), Mock(), Mock(), platform, background=group, on_live=callback)
            with (
                patch.object(poll, "_hot_retry_delay", AsyncMock(side_effect=[0, None])),
                patch.object(poll, "current", AsyncMock(side_effect=Changed)),
                patch.object(poll, "save", AsyncMock()) as save,
            ):
                await poll._capture(account, Mock(spec=SessionLease), uuid4())
                callback.assert_awaited_once()
                save.assert_not_awaited()

    asyncio.run(run())


def test_hot_retry_uses_immediate_exponential_backoff_only_for_recoverable_runs() -> None:
    now = datetime(2026, 12, 19, 13, 20, tzinfo=UTC)

    def run(attempt: int, *, failure: str = "NETWORK") -> RecordingRun:
        return RecordingRun(
            id=uuid4(),
            session_id=uuid4(),
            run_no=attempt + 1,
            fence=attempt + 1,
            state="FAILED",
            started_at=now - timedelta(seconds=2),
            ended_at=now - timedelta(seconds=1),
            process_info={
                "auto_identity": "a" * 64,
                "synthetic": False,
                "continuous": True,
                "retry_policy": "douyin_enter_v1",
                "stop_reason": "PRECHECK",
                "reconnect_attempt": attempt,
                "media_requested": True,
                "media_failure": failure,
            },
        )

    assert [hot_retry_delay(run(i), now) for i in range(7)] == [1, 2, 4, 8, 16, 30, 30]
    assert hot_retry_delay(run(0, failure="REDIRECT_REJECTED"), now) is None
    closed = run(0)
    closed.state = "STOPPED"
    closed.process_info = {**closed.process_info, "stop_reason": "OFFLINE"}
    assert hot_retry_delay(closed, now) is None
    # 仅普通监控重新报告同场 LIVE 时进入 AutoRecorder 的恢复门禁。
    from finintel.recording.retry import automatic_retry

    resume = automatic_retry(closed, "a" * 64, now)
    assert resume
    assert resume.anchor == closed.id
    assert resume.observed_after == closed.ended_at
    assert automatic_retry(closed, "changed", now) is None
    closed.process_info["manual_stop"] = True
    assert automatic_retry(closed, "a" * 64, now) is None


@pytest.mark.parametrize("policy", ["bili_incident_v1", "douyin_enter_v1"])
def test_database_wait_reconnect_requires_verified_video_and_same_identity(policy: str) -> None:
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    info = {
        "auto_identity": "fixture",
        "synthetic": False,
        "continuous": True,
        "reconnect_attempt": 1,
        "media_requested": True,
        "retry_policy": policy,
        "stop_reason": "FAILURE",
        "stop_error_stage": "CAPTURE",
        "recoverable_failure": "RecordingDatabaseBusy",
    }
    run = RecordingRun(id=uuid4(), run_no=2, state="INTERRUPTED", ended_at=now, process_info=info)
    assert automatic_retry(run, "fixture", now) is None
    run.process_info = {**info, "recovered_video_end_ms": 20000}
    retry = automatic_retry(run, "fixture", now)
    assert retry is not None
    assert retry.anchor == run.id
    assert retry.attempt == 2
    assert automatic_retry(run, "other", now) is None
    for change in (
        {"manual_stop": True},
        {"error_code": "PERMISSION_DENIED"},
        {"recoverable_failure": "OperationalError"},
    ):
        run.process_info = {**info, "recovered_video_end_ms": 20000, **change}
        assert automatic_retry(run, "fixture", now) is None


def test_hls_to_flv_first_handoff_has_no_fixed_wait() -> None:
    now = datetime.now(UTC)
    run = RecordingRun(id=uuid4(), run_no=1, state="STOPPED", ended_at=now)
    info = {
        "auto_identity": "fixture",
        "continuous": True,
        "synthetic": False,
        "retry_policy": "douyin_enter_v1",
        "reconnect_attempt": 0,
        "stop_reason": "TIMEOUT",
        "media_requested": True,
        "media_started": True,
        "input_protocol": "HLS",
        "next_input_protocol": "FLV",
    }
    run.process_info = info
    assert hot_retry_delay(run, now) == 0
    run.process_info = {**info, "reconnect_attempt": 1}
    assert hot_retry_delay(run, now) == 2
    for attempt in (1, 2):
        run.process_info = {
            **info,
            "reconnect_attempt": attempt,
            "input_first_media_at": now.isoformat(),
            "hls_failure": "MediaStalled",
            "hls_idle_ms": 12000,
        }
        assert hot_retry_delay(run, now) == 0
        run.process_info["hls_idle_ms"] = 50
        assert hot_retry_delay(run, now) == 2**attempt
    run.process_info = {**info, "manual_stop": True}
    assert hot_retry_delay(run, now) is None
    run.process_info = {**info, "stop_reason": "OFFLINE"}
    assert hot_retry_delay(run, now) is None


def test_hot_retry_survives_no_media_reflow_lease_race_but_not_target_change() -> None:
    now = datetime(2026, 12, 19, 14, 0, tzinfo=UTC)
    run = RecordingRun(
        id=uuid4(),
        session_id=uuid4(),
        run_no=5,
        fence=5,
        state="FAILED",
        started_at=now - timedelta(seconds=3),
        ended_at=now - timedelta(seconds=2),
        process_info={
            "auto_identity": "a" * 64,
            "synthetic": False,
            "continuous": True,
            "retry_policy": "douyin_enter_v1",
            "stop_reason": "PRECHECK",
            "reconnect_attempt": 4,
            "douyin_reflow_failure": "LEASE_STALE",
        },
    )
    assert hot_retry_delay(run, now) == 16
    for terminal in ("TARGET_CHANGED", "ENTER_ANCHOR_MISMATCH", "ACCESS_UNAVAILABLE"):
        run.process_info = {**run.process_info, "douyin_reflow_failure": terminal}
        assert hot_retry_delay(run, now) is None


def test_capture_task_stays_hot_after_transient_failure_and_rechecks() -> None:
    async def exercise() -> None:
        account = Mock(spec=PlatformAccount)
        lease = Mock(spec=SessionLease)
        session = uuid4()
        callback = AsyncMock()
        poller = LivePoll(Mock(), Mock(), Mock(), "douyin", on_live=callback)
        stub_poll(poller, "_hot_retry_delay", side_effect=[0, None])
        poll = stub_poll(poller, "poll", return_value=(account, lease, session))
        await poller._capture(account, lease, session)
        assert callback.await_count == 2
        poll.assert_awaited_once_with(account)

    asyncio.run(exercise())


def test_verified_monitor_reflow_is_primed_for_same_capture_only() -> None:
    from finintel.recording.automatic import AutoRecorder

    recorder = AutoRecorder(Mock(), Mock(), Mock(), Path("/tmp/media"), Path("/tmp/s"), "douyin")
    first, second = uuid4(), uuid4()
    payload: dict[str, object] = {"status_code": 0, "data": {"room": {"id": 55}}}
    recorder.prime_reflow(first, payload)
    assert recorder._reflow_hint(first) == ("reflow", payload)
    assert recorder._reflow_hint(second) is None
    replacement: dict[str, object] = {"data": {"room": {"id": 56}}}
    recorder.prime_reflow(first, replacement, "enter")
    assert recorder._reflow_hint(first) == ("enter", replacement)

    primed = Mock()

    class Capture:
        def prime_reflow(self, session_id: Any, value: dict[str, object], kind: str) -> None:
            primed(session_id, value, kind)

        async def __call__(self, *args: object) -> None:
            return None

    async def exercise() -> None:
        poller = LivePoll(Mock(), Mock(), Mock(), "douyin", on_live=Capture())
        account, lease = Mock(spec=PlatformAccount), Mock(spec=SessionLease)
        poller.capture_hints[first] = (datetime.now(UTC), "enter", payload)
        stub_poll(poller, "_hot_retry_delay", side_effect=[0, None])
        stub_poll(poller, "poll", return_value=(account, lease, first))
        await poller._capture(account, lease, first)
        primed.assert_called_once_with(first, payload, "enter")
        assert first not in poller.capture_hints

    asyncio.run(exercise())


def test_retry_is_bound_to_original_authorization_without_elapsed_cutoff() -> None:
    from datetime import UTC, datetime, timedelta

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    start = now - timedelta(minutes=5)
    run = RecordingRun(
        id=uuid4(),
        run_no=2,
        ended_at=now,
        state="FAILED",
        process_info={
            "auto_identity": "one",
            "synthetic": False,
            "continuous": True,
            "media_requested": True,
            "media_failure": "NETWORK",
            "stop_reason": "PRECHECK",
            "reconnect_attempt": 1,
            "retry_since": start.isoformat(),
        },
    )
    retry = automatic_retry(run, "one", now)
    assert retry
    assert retry.attempt == 2
    assert retry.since == start
    assert automatic_retry(run, "two", now) is None
    later = automatic_retry(run, "one", now + timedelta(hours=2))
    assert later
    assert later.attempt == 2
    assert later.since == start
    run.process_info["reconnect_attempt"] = 3
    fourth = automatic_retry(run, "one", now + timedelta(hours=2))
    assert fourth is not None
    assert fourth.attempt == 4
    original = dict(run.process_info)
    for change in (
        {"manual_stop": True},
        {"error_code": "PERMISSION_DENIED"},
        {"media_failure": "REDIRECT_REJECTED"},
        {"stop_reason": "STORAGE"},
        {"pid": 1},
        {"reconnect_attempt": -1},
        {"retry_since": "invalid"},
    ):
        run.process_info = {**original, **change}
        assert automatic_retry(run, "one", now) is None


def test_reviewed_auth_resume_is_bound_to_exhausted_douyin_precheck() -> None:
    from datetime import UTC, datetime, timedelta

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    prior = uuid4()
    disconnect = now - timedelta(minutes=6)
    run = RecordingRun(
        id=uuid4(),
        run_no=4,
        state="FAILED",
        ended_at=now,
        process_info={
            "auto_identity": "one",
            "synthetic": False,
            "continuous": True,
            "retry_policy": "douyin_enter_v1",
            "stop_reason": "PRECHECK",
            "reconnect_attempt": 3,
            "continued_from": str(prior),
            "retry_since": disconnect.isoformat(),
        },
    )
    retry = automatic_retry(run, "one", now + timedelta(minutes=10), reviewed_auth=run.id)
    assert retry
    assert retry.prior_id == run.id
    assert retry.anchor == prior
    assert retry.attempt == 3
    assert retry.since == disconnect
    assert retry.observed_after == now
    assert automatic_retry(run, "one", now, reviewed_auth=uuid4()) is None
    original = dict(run.process_info)
    for change in (
        {"reconnect_attempt": 2},
        {"media_requested": True},
        {"manual_stop": True},
        {"retry_policy": "bili_incident_v1"},
        {"continued_from": "invalid"},
        {"retry_since": (now + timedelta(seconds=1)).isoformat()},
    ):
        run.process_info = {**original, **change}
        assert automatic_retry(run, "one", now, reviewed_auth=run.id) is None


def test_reviewed_auth_resume_is_bound_to_exhausted_sealed_douyin_run() -> None:
    from datetime import UTC, datetime, timedelta

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    prior = uuid4()
    since = now - timedelta(hours=2)
    run = RecordingRun(
        id=uuid4(),
        run_no=5,
        state="STOPPED",
        ended_at=now - timedelta(minutes=10),
        process_info={
            "auto_identity": "one",
            "synthetic": False,
            "continuous": True,
            "retry_policy": "douyin_enter_v1",
            "stop_reason": "AUTH_UNKNOWN",
            "reconnect_attempt": 3,
            "continued_from": str(prior),
            "retry_since": since.isoformat(),
            "media_started": True,
            "manifest": "manifest.json",
            "start_ms": 3_000_000,
            "last_end_ms": 8_000_000,
        },
    )
    retry = automatic_retry(run, "one", now, reviewed_auth=run.id)
    assert retry
    assert retry.anchor == run.id
    assert retry.attempt == 3
    assert retry.since == since
    assert retry.observed_after == run.ended_at
    assert retry.reviewed_auth == run.id
    assert automatic_retry(run, "one", now, reviewed_auth=uuid4()) is None
    original = dict(run.process_info)
    for change in (
        {"stop_reason": "NETWORK"},
        {"reconnect_attempt": 2},
        {"media_started": False},
        {"manifest": None},
        {"last_end_ms": 3_000_000},
        {"manual_stop": True},
        {"error_code": "AUTH_BLOCKED"},
        {"retry_policy": "bili_incident_v1"},
        {"continued_from": str(run.id)},
        {"retry_since": (now + timedelta(seconds=1)).isoformat()},
    ):
        run.process_info = {**original, **change}
        assert automatic_retry(run, "one", now, reviewed_auth=run.id) is None


def test_admitted_resume_is_not_expired_again_during_preflight() -> None:
    import asyncio
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from finintel.recording.bili_trial import BiliTrial

    now = datetime.now(UTC)
    session_id = uuid4()
    account_id = uuid4()
    cursor = SimpleNamespace(
        state="LIVE",
        cursor_data={
            "session_id": str(session_id),
            "provider_room_id": "provider",
            "revision": 7,
        },
        last_success_at=now,
    )

    @asynccontextmanager
    async def session() -> AsyncIterator[AsyncMock]:
        yield AsyncMock(scalar=AsyncMock(return_value=cursor))

    trial = object.__new__(BiliTrial)
    trial.db = Mock(session=session)
    trial.provider_room_id = "provider"
    trial.scope = session_id
    trial.resume = Mock(observed_after=now - timedelta(minutes=7))
    trial.disconnected_at = now - timedelta(minutes=6)
    binding = Mock(account_id=account_id, revision=7)
    assert asyncio.run(trial._live(binding)) is True


def test_redirect_review_stays_bound_to_the_failure() -> None:
    from datetime import UTC, datetime, timedelta

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    run = RecordingRun(
        id=uuid4(),
        run_no=3,
        state="FAILED",
        ended_at=now,
        process_info={
            "auto_identity": "fixture",
            "continuous": True,
            "synthetic": False,
            "stop_reason": "PRECHECK",
            "media_requested": True,
            "reconnect_attempt": 2,
            "media_failure": "REDIRECT_REJECTED",
        },
    )
    assert automatic_retry(run, "fixture", now) is None
    retry = automatic_retry(run, "fixture", now, reviewed_redirect=run.id)
    assert retry
    assert retry.attempt == 0
    assert automatic_retry(run, "fixture", now, reviewed_redirect=uuid4()) is None
    assert automatic_retry(run, "different", now, reviewed_redirect=run.id) is None
    run.run_no = 4
    run.process_info["reconnect_attempt"] = 3
    later = now + timedelta(minutes=15)
    assert automatic_retry(run, "fixture", later) is None
    reviewed = automatic_retry(run, "fixture", later, reviewed_redirect=run.id)
    assert reviewed
    assert reviewed.attempt == 0
    assert reviewed.observed_after == now
    for field in ("pid", "error_code", "manual_stop", "media_started", "continued_from"):
        run.process_info[field] = True
        assert automatic_retry(run, "fixture", later, reviewed_redirect=run.id) is None
        del run.process_info[field]


def test_reconnect_counts_consecutive_faults_only_for_both_active_policies() -> None:
    from datetime import UTC, datetime

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    run = RecordingRun(
        id=uuid4(),
        run_no=8,
        state="STOPPED",
        ended_at=now,
        process_info={
            "auto_identity": "fixture",
            "continuous": True,
            "synthetic": False,
            "stop_reason": "NETWORK",
            "media_requested": True,
            "media_started": True,
            "reconnect_attempt": 3,
            "start_ms": 900_000,
            "last_end_ms": 1_200_000,
            "gaps": [{"end_ms": 900_000}],
        },
    )
    first = automatic_retry(run, "fixture", now)
    assert first
    assert first.attempt == 4
    for policy in ("bili_incident_v1", "douyin_enter_v1"):
        run.process_info["retry_policy"] = policy
        retry = automatic_retry(run, "fixture", now)
        assert retry
        assert retry.attempt == 1
        assert retry.anchor == run.id
    run.process_info["gaps"].append({"end_ms": 900_001})
    retry = automatic_retry(run, "fixture", now)
    assert retry is not None
    assert retry.attempt == 4
    run.process_info["gaps"] = []
    run.process_info["last_end_ms"] -= 1
    retry = automatic_retry(run, "fixture", now)
    assert retry is not None
    assert retry.attempt == 4
    run.process_info["reconnect_attempt"] = 1
    retry = automatic_retry(run, "fixture", now)
    assert retry
    assert retry.attempt == 2


@pytest.mark.parametrize("key", ["pull_datas", "live_core_sdk_data"])
def test_douyin_nested_flv(key: str) -> None:
    import json

    url = "https://pull-flv-x.douyincdn.com/live/test.flv?fixture=1"
    core = {"data": {"origin": {"main": {"flv": url}}}}
    stream: dict[str, Any] = {key: {"pull_data": {"stream_data": json.dumps(core)}}}
    room = {"status": 2, "owner": {"sec_uid": "fixture"}, "id_str": "789", "stream_url": stream}
    payload: dict[str, object] = {"status_code": 0, "data": {"data": [room]}}
    assert douyin_flv(payload, "fixture", "789", "123") == url
    stream[key]["pull_data"]["stream_data"] = json.dumps(
        {"data": {"origin": {"main": {"flv": url, "drm": True}}}}
    )
    with pytest.raises(PreflightBlocked):
        douyin_flv(payload, "fixture", "789", "123")
    stream[key]["pull_data"]["stream_data"] = json.dumps(core)
    stream["is_paid"] = True
    with pytest.raises(PreflightBlocked):
        douyin_flv(payload, "fixture", "789", "123")


def test_douyin_rotates_only_verified_candidates() -> None:
    host = "https://pull-flv-x.douyincdn.com/live/"
    first = host + "a.flv?fixture=1"
    second = host + "b.flv?fixture=2"
    room = {
        "status": 2,
        "id_str": "789",
        "owner": {"sec_uid": "fixture"},
        "stream_url": {
            "flv_pull_url": {"SD1": first, "SD2": first, "HD1": host + "c.flv?expires=1000000000"},
            "live_core_sdk_data": {
                "pull_data": {"stream_data": {"data": {"origin": {"main": {"flv": second}}}}}
            },
        },
    }
    payload: dict[str, object] = {"status_code": 0, "data": {"data": [room]}}
    assert [douyin_flv(payload, "fixture", "789", "123", attempt=i) for i in range(4)] == [
        first,
        second,
        first,
        second,
    ]
    assert douyin_flvs(payload, "fixture", "789", "123", attempt=1) == [second, first]


def test_douyin_automatic_prefers_verified_origin_flv() -> None:
    host = "https://pull-flv-x.douyincdn.com/live/"
    sd = host + "a.flv?fixture=1"
    origin = host + "original.flv?fixture=2"
    hls = host + "original.m3u8?fixture=3"
    stream = {
        "flv_pull_url": {"SD1": sd},
        "hls_pull_url_map": {"ORIGIN": hls},
        "live_core_sdk_data": {
            "pull_data": {
                "stream_data": {
                    "data": {
                        "origin": {
                            "main": {"flv": origin, "hls": hls, "sdk_params": {"VCodec": "h264"}}
                        }
                    }
                }
            }
        },
    }
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {
            "data": [
                {
                    "status": 2,
                    "id_str": "789",
                    "owner": {"sec_uid": "fixture"},
                    "stream_url": stream,
                }
            ]
        },
    }
    assert douyin_flvs(payload, "fixture", "789", "123", automatic=True, include_hls=True) == [
        origin,
        sd,
        hls,
    ]
    assert douyin_flvs(payload, "fixture", "789", "123", automatic=True, attempt=1) == [origin, sd]
    assert douyin_flv(payload, "fixture", "789", "123") == sd


def test_douyin_reflow_can_supply_media_only_after_full_identity_gate() -> None:
    room = {
        "status": 2,
        "id_str": "789",
        "owner": {"sec_uid": "fixture", "web_rid": "123"},
        "stream_url": {
            "flv_pull_url": {"SD1": "https://pull-flv-x.douyincdn.com/live/reflow.flv?fixture=1"}
        },
    }
    payload: dict[str, object] = {"status_code": 0, "data": {"room": room}}
    normalized = douyin_reflow_as_enter(payload, "fixture", "789", "123")
    assert douyin_flvs(normalized, "fixture", "789", "123") == [
        "https://pull-flv-x.douyincdn.com/live/reflow.flv?fixture=1"
    ]
    with pytest.raises(PreflightBlocked, match="REFLOW_NOT_LIVE"):
        douyin_reflow_as_enter(
            {"status_code": 0, "data": {"room": {**room, "status": 4}}},
            "fixture",
            "789",
            "123",
        )
    with pytest.raises(PreflightBlocked, match="REFLOW_BINDING_MISMATCH"):
        douyin_reflow_as_enter(payload, "fixture", "789", "124")


def test_enter_retry_excludes_old_or_ambiguous_attempts() -> None:
    from datetime import UTC, datetime, timedelta

    from finintel.auth.poll_errors import ENTER_RECOVERABLE, ENTER_RETRY
    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    run = RecordingRun(id=uuid4(), run_no=1, state="FAILED", ended_at=now)
    base = {
        "auto_identity": "fixture",
        "continuous": True,
        "synthetic": False,
        "retry_policy": "douyin_enter_v1",
        "stop_reason": "PRECHECK",
        "reconnect_attempt": 0,
        "douyin_enter_failure": "ENTER_NO_RESPONSE",
    }
    assert ENTER_RECOVERABLE.difference(ENTER_RETRY) == {"ENTER_NOT_LIVE", "ENTER_STREAM_MISSING"}
    for code in ENTER_RECOVERABLE:
        run.process_info = {**base, "douyin_enter_failure": code}
        retry = automatic_retry(run, "fixture", now)
        assert retry
        assert retry.anchor is None
        assert retry.attempt == 1
        assert automatic_retry(run, "changed", now) is None
        assert automatic_retry(run, "fixture", now + timedelta(seconds=301))
    run.process_info = {**base, "douyin_enter_failure": "ENTER_NOT_LIVE"}
    for attempt, run_no in ((0, 1), (1, 2), (2, 3)):
        run.run_no = run_no
        run.process_info["reconnect_attempt"] = attempt
        retry = automatic_retry(run, "fixture", now)
        assert retry
        assert retry.attempt == attempt + 1
    run.run_no = 8
    run.process_info["reconnect_attempt"] = 3
    retry = automatic_retry(run, "fixture", now)
    assert retry
    assert retry.attempt == 4
    mixed = {**base, "media_requested": True, "media_failure": "NETWORK", "media_attempts": 6}
    for code in ENTER_RECOVERABLE:
        run.process_info = {**mixed, "douyin_enter_failure": code}
        assert automatic_retry(run, "fixture", now)
    for change in (
        {"douyin_enter_failure": "ENTER_MISMATCH"},
        {"media_failure": "LIMITED"},
        {"media_failure": "REDIRECT_REJECTED"},
        {"precheck_terminal": "TARGET_CHANGED"},
        {"manual_stop": True},
        {"pid": 1},
    ):
        run.process_info = {**mixed, **change}
        assert automatic_retry(run, "fixture", now) is None
    for terminal_change in (
        {"douyin_enter_failure": None},
        {"douyin_enter_failure": "ENTER_INVALID"},
        {"douyin_enter_failure": "ENTER_REJECTED"},
        {"retry_policy": "bili_incident_v1"},
        {"retry_policy": None},
        {"media_failure": "LIMITED"},
        {"media_requested": True},
        {"error_code": "PERMISSION_DENIED"},
        {"manual_stop": True},
        {"pid": 1},
        {"media_started": True},
        {"reconnect_attempt": -1},
        {"last_end_ms": 2000},
    ):
        run.process_info = {**base, **terminal_change}
        assert automatic_retry(run, "fixture", now) is None


def test_playback_origin_only_skips_a_leading_no_media_precheck_retry() -> None:
    from finintel.db.models import RecordingRun
    from finintel.recording.playback import PlaybackSpan, playback_origin

    spans = [
        PlaybackSpan(
            kind="GAP",
            segment_id=None,
            start_ms=0,
            end_ms=31382,
            gap_cause="CAPTURE_PAUSE",
            gap_precision="WALL_CLOCK_ESTIMATE",
        ),
        PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=31382, end_ms=473639),
    ]
    failed = RecordingRun(
        id=uuid4(),
        run_no=1,
        state="FAILED",
        process_info={"stop_reason": "PRECHECK", "douyin_enter_failure": "ENTER_NOT_LIVE"},
    )
    recorded = RecordingRun(
        id=uuid4(), run_no=2, state="STOPPED", process_info={"media_started": True}
    )
    assert playback_origin(spans, [failed, recorded]) == 31382

    # 首次运行已有媒体失败、没有运行证据，或首段不是紧邻可播录像时，不能
    # 把真实录制暂停（例如正常录像开始后的暂停）从回放隐藏。
    touched_media = RecordingRun(
        id=uuid4(),
        run_no=1,
        state="FAILED",
        process_info={"stop_reason": "PRECHECK", "media_requested": True},
    )
    assert playback_origin(spans, [touched_media, recorded]) == 0
    assert playback_origin(spans, [recorded]) == 0
    assert playback_origin(spans, []) == 0
    assert playback_origin([spans[1]], [failed, recorded]) == 0


@pytest.mark.parametrize("host", ["pull-cold-f5.douyincdn.com", "pull-cold-l26.douyincdn.com"])
def test_cold_cdn_from_enter_to_egress_and_redirect(host: str) -> None:
    signed = "/live/track_1.flv?b=%2F&a=1&b=2"
    raw = "http://" + host + signed
    expected = "https://" + host + signed
    main = {"flv": raw}
    stream = {
        "flv_pull_url": {"SD1": raw},
        "live_core_sdk_data": {"pull_data": {"stream_data": {"data": {"sd": {"main": main}}}}},
    }
    room = {"status": 2, "id_str": "789", "stream_url": stream}
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {"user": {"sec_uid": "fixture"}, "data": [room]},
    }
    assert douyin_flv(payload, "fixture", "789", "123") == expected
    del stream["flv_pull_url"]
    assert douyin_flv(payload, "fixture", "789", "123", attempt=1) == expected
    assert media_host(expected, "douyin") == host
    assert media_host(expected, "bilibili") == host
    reply = h11.Response(status_code=302, headers=[(b"location", expected.encode())])
    assert _redirect(reply, "pull-flv-f26.douyinliving.com", "douyin") == expected
    with pytest.raises(PreflightBlocked, match="ENTER_ROOM_MISMATCH"):
        douyin_flv(payload, "fixture", "987", "123")


@pytest.mark.parametrize(
    "target",
    [
        "pull-cold-f5.douyincdn.com:8443",
        "user@pull-cold-f5.douyincdn.com",
        "pull-cold-f5.douyincdn.com@127.0.0.1",
        "pull-cold-f5.douyincdn.com/../private",
    ],
)
def test_cold_cdn_rejects_invalid_authority_or_path(target: str) -> None:
    url = "https://" + target + "/live/a.flv?fixture=1"
    with pytest.raises(ValueError, match=r"PORT|USERINFO|官方 FLV"):
        media_host(url, "douyin")
    reply = h11.Response(status_code=302, headers=[(b"location", url.encode())])
    with pytest.raises(RedirectRejected):
        _redirect(reply, "pull-cold-f5.douyincdn.com", "douyin")


def test_douyin_rejected_cdn_only_logs_classification(caplog: pytest.LogCaptureFixture) -> None:
    urls = {
        "SD1": "https://127.0.0.1/live/private.flv?token=sensitive",
        "SD2": "https://external.invalid:8443/live/private.flv?token=sensitive",
    }
    room = {"status": 2, "id_str": "789", "stream_url": {"flv_pull_url": urls}}
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {"user": {"sec_uid": "fixture"}, "data": [room]},
    }
    with pytest.raises(PreflightBlocked, match=r"^FLV_UNAVAILABLE$"):
        douyin_flv(payload, "fixture", "789", "123")
    assert caplog.messages == ["抖音 FLV 主机拒绝 reason=IP_LITERAL,PORT"]


def test_douyin_automatic_trusted_host_labels_are_left_to_dns_and_tls() -> None:
    url = "https://video.edge.example/live/a.flv?sig=fixture"
    urls = {"SD1": url}
    room = {"status": 2, "id_str": "789", "stream_url": {"flv_pull_url": urls}}
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {"user": {"sec_uid": "fixture"}, "data": [room]},
    }
    assert douyin_flv(payload, "fixture", "789", "123", automatic=True) == url
    assert douyin_flv(payload, "fixture", "789", "123") == url
    response = h11.Response(status_code=302, headers=[(b"location", url.encode())])
    assert _redirect(response, "pull-flv-x.douyincdn.com", "douyin") == url
    with pytest.raises(PreflightBlocked, match="ENTER_ANCHOR_MISMATCH"):
        douyin_flv(payload, "other", "789", "123", automatic=True)
    for host in (
        "bad_host.douyincdn.com",
        "-bad.douyincdn.com",
        "bad-.douyincdn.com",
        "a" * 64 + ".douyincdn.com",
        "a..douyincdn.com",
        "edge.123",
        "localhost",
    ):
        accepted = url.replace("video.edge.example", host)
        urls["SD1"] = accepted
        assert douyin_flv(payload, "fixture", "789", "123", automatic=True) == accepted
        response = h11.Response(status_code=302, headers=[(b"location", accepted.encode())])
        assert _redirect(response, "video.edge.example", "douyin", trusted_cdn=True) == accepted


def test_douyin_automatic_keeps_url_authority_boundaries() -> None:
    url = "https://video.edge.example/live/a.flv?sig=fixture"
    urls = {"SD1": url}
    room = {"status": 2, "id_str": "789", "stream_url": {"flv_pull_url": urls}}
    payload: dict[str, object] = {
        "status_code": 0,
        "data": {"user": {"sec_uid": "fixture"}, "data": [room]},
    }
    for host in (
        "127.0.0.1",
        "[::1]",
        "x@cdn.example",
        "cdn.example:8443",
    ):
        urls["SD1"] = url.replace("video.edge.example", host)
        with pytest.raises(PreflightBlocked, match="FLV_UNAVAILABLE"):
            douyin_flv(payload, "fixture", "789", "123", automatic=True)
        response = h11.Response(status_code=302, headers=[(b"location", urls["SD1"].encode())])
        with pytest.raises(RedirectRejected):
            _redirect(response, "video.edge.example", "douyin", trusted_cdn=True)


def test_douyin_redirect_review_preserves_budget_and_rejects_stale_run() -> None:
    from datetime import UTC, datetime, timedelta

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    run = RecordingRun(id=uuid4(), run_no=2, state="FAILED", ended_at=now - timedelta(minutes=10))
    base = {
        "auto_identity": "fixture",
        "continuous": True,
        "synthetic": False,
        "retry_policy": "douyin_enter_v1",
        "stop_reason": "PRECHECK",
        "reconnect_attempt": 1,
        "media_requested": True,
        "media_attempts": 1,
        "media_source": "DOUYIN",
        "media_failure": "REDIRECT_REJECTED",
        "media_failure_detail": "REDIRECT_REJECTED",
        "restart_failed_run": str(uuid4()),
    }
    run.process_info = base
    assert automatic_retry(run, "fixture", now) is None
    assert automatic_retry(run, "fixture", now, reviewed_douyin=uuid4()) is None
    assert automatic_retry(run, "other", now, reviewed_douyin=run.id) is None
    retry = automatic_retry(run, "fixture", now, reviewed_douyin=run.id)
    assert retry
    assert retry.attempt == 2
    assert retry.reviewed_douyin == run.id
    for change in (
        {"manual_stop": True},
        {"media_started": True},
        {"media_attempts": 2},
        {"media_failure": "PERMISSION_DENIED"},
        {"pid": 1},
        {"last_end_ms": 1},
        {"reviewed_redirect_run": str(uuid4())},
        {"retry_policy": "bili_incident_v1"},
    ):
        run.process_info = {**base, **change}
        assert automatic_retry(run, "fixture", now, reviewed_douyin=run.id) is None
    run.run_no = 4
    run.process_info = {**base, "reconnect_attempt": 3}
    assert automatic_retry(run, "fixture", now, reviewed_douyin=run.id) is None


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_poll_temporary_failure_keeps_unknown_and_passes_fixed_diagnostic(
    platform: Any,
) -> None:
    from unittest.mock import patch

    from finintel.auth.poll_errors import PollTemporary

    async def check() -> None:
        poller = LivePoll(Mock(), Mock(), Mock(), platform)
        sessions = Mock()
        sessions.acquire = AsyncMock()
        sessions.remaining.return_value = 60
        poller.sessions = sessions
        account = Mock(spec=PlatformAccount)
        account.id = uuid4()
        with (
            patch.object(poller, "current", AsyncMock()),
            patch.object(poller, "observe", AsyncMock(side_effect=PollTemporary("SERVER_ERROR"))),
            patch.object(poller, "save", AsyncMock(return_value=None)) as save,
        ):
            await poller.poll(account)
            assert save.await_args
            assert save.await_args.args[1].status == "UNKNOWN"
            assert save.await_args.args[2] == "ERROR"
            assert save.await_args.kwargs["diagnostic"] == "SERVER_ERROR"

    asyncio.run(check())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_live_poll_uses_direct_transport_lease_without_identity_acquire(
    platform: Platform,
) -> None:
    from unittest.mock import patch

    from finintel.auth.platform_sessions import SessionLease
    from finintel.collection.rooms import Observation

    async def check() -> None:
        sessions = Mock()
        sessions.live_transport_enabled.return_value = True
        lease = Mock(spec=SessionLease)
        lease.direct = True
        record = Mock()
        sessions.acquire = AsyncMock()
        sessions.acquire_direct = AsyncMock(return_value=lease)
        sessions.store.active = AsyncMock(return_value=record)
        sessions.current = Mock(return_value=True)
        poller = LivePoll(Mock(), sessions, Mock(), platform)
        account = Mock(spec=PlatformAccount)
        account.id = uuid4()
        with (
            patch.object(poller, "current", AsyncMock()),
            patch.object(poller, "observe", AsyncMock(return_value=Observation("OFFLINE"))),
            patch.object(poller, "save", AsyncMock(return_value=None)) as save,
        ):
            await poller.poll(account)
        sessions.acquire_direct.assert_awaited_once_with(platform, min_remaining=55)
        sessions.acquire.assert_not_awaited()
        assert save.await_args is not None
        assert save.await_args.kwargs["verified"] == (lease, record)

    asyncio.run(check())


@pytest.mark.parametrize(
    "diagnostic", ["NAV_TIMEOUT", "SERVER_ERROR", "NETWORK_INTERRUPTED", "NO_RESPONSE"]
)
def test_temporary_probe_scope(diagnostic: str) -> None:
    from finintel.collection.live_poll import transient_probe

    assert transient_probe("douyin", diagnostic)
    assert transient_probe("bilibili", diagnostic)
    for denied in (
        "AUTH_BLOCKED",
        "READ_INVALID",
        "TARGET_MISMATCH",
        "STATUS_UNKNOWN",
        "VERIFY",
        None,
    ):
        assert not transient_probe("douyin", denied)
        assert not transient_probe("bilibili", denied)


@pytest.mark.parametrize("tracking", [False, True])
def test_shared_probe_recovers_at_normal_cadence_before_bounded_backoff(tracking: bool) -> None:
    from finintel.collection.live_poll import transient_poll_wait

    assert transient_poll_wait(1, 5, tracking, "NO_RESPONSE") == 5
    assert transient_poll_wait(2, 5, tracking, "SERVER_ERROR") == 5
    assert transient_poll_wait(3, 5, tracking, "NETWORK_INTERRUPTED") == 10
    assert transient_poll_wait(10, 5, tracking, "NO_RESPONSE") == (10 if tracking else 15)
    assert transient_poll_wait(10, 5, tracking, "OFFLINE_UNCONFIRMED") == 5


def test_bilibili_temporary_media_failure_uses_shared_hot_retry_policy() -> None:
    from finintel.recording.bili_trial import stop_reason

    now = datetime.now(UTC)
    run = RecordingRun(
        id=uuid4(),
        session_id=uuid4(),
        run_no=1,
        fence=1,
        state="FAILED",
        started_at=now,
        ended_at=now,
        process_info={
            "auto_identity": "a" * 64,
            "synthetic": False,
            "continuous": True,
            "retry_policy": "bili_incident_v1",
            "stop_reason": "PRECHECK",
            "reconnect_attempt": 0,
            "media_failure": "NETWORK",
            "media_failure_detail": "SERVER_ERROR",
        },
    )
    assert hot_retry_delay(run, now) == 1
    assert stop_reason(PreflightBlocked("NETWORK")) == ("NETWORK", True)
    run.process_info = {**run.process_info, "media_failure_detail": "RAW_UPSTREAM_BODY"}
    assert hot_retry_delay(run, now) is None
    run.process_info = {**run.process_info, "media_failure": "PERMISSION_DENIED"}
    assert hot_retry_delay(run, now) is None


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
def test_read_retry_and_legacy_pause_recovery(platform: Any) -> None:
    async def exercise() -> None:
        account = PlatformAccount(
            id=uuid4(), platform=platform, live_enabled=True, room_binding_revision=1
        )
        cursor = Mock(cursor_data={"revision": 1, "errors": 3}, state="UNKNOWN")
        db = Mock()
        db.get = AsyncMock(
            side_effect=lambda model, *args, **kwargs: (
                account if model is PlatformAccount else Mock(active=True, archived_at=None)
            )
        )
        db.scalar = AsyncMock(return_value=cursor)
        db.begin.return_value = AsyncMock()
        database = Mock()
        database.session.return_value = AsyncMock()
        database.session.return_value.__aenter__.return_value = db
        poller = LivePoll(database, Mock(), Mock(), platform)
        with patch("finintel.collection.live_poll.observe_session", AsyncMock(return_value={})):
            for count in range(4, 13):
                await poller.save(account, Observation(), "ERROR", None, diagnostic="READ_FAILED")
                assert cursor.cursor_data["errors"] == count
                assert cursor.cursor_data["reason"] == "ERROR"
                assert 0 < (cursor.next_poll_at - datetime.now(UTC)).total_seconds() <= 300
            await poller.save(account, Observation(), "LIMITED", 600)
            assert (cursor.next_poll_at - datetime.now(UTC)).total_seconds() > 590
            await poller.save(
                account, Observation(), "PAUSED", None, diagnostic="PERMISSION_DENIED"
            )
            assert cursor.next_poll_at is None

        rows = Mock()
        rows.all.return_value = [(account, cursor)]
        db.execute = AsyncMock(return_value=rows)
        db.scalar = AsyncMock(return_value=None)
        with patch.object(poller, "poll", AsyncMock()) as poll:
            await poller.tick()
            poll.assert_not_awaited()
            cursor.cursor_data.update(diagnostic="READ_FAILED", errors=4)
            await poller.tick()
            poll.assert_awaited_once_with(account)

    asyncio.run(exercise())


def test_read_error_log_and_monitor_projection(caplog: pytest.LogCaptureFixture) -> None:
    from finintel.live_read import monitor_page

    async def exercise() -> None:
        account = PlatformAccount(
            id=uuid4(), creator_id=uuid4(), platform="bilibili", room_binding_revision=1
        )
        sessions = Mock()
        sessions.acquire = AsyncMock()
        poller = LivePoll(Mock(), sessions, Mock(), "bilibili")
        with (
            patch.object(poller, "current", AsyncMock()),
            patch.object(
                poller, "observe", AsyncMock(side_effect=OSError(54, "token=secret-fixture"))
            ),
            patch.object(poller, "save", AsyncMock(return_value=None)) as save,
        ):
            await poller.poll(account)
            assert save.await_args
            assert save.await_args.kwargs["diagnostic"] == "READ_FAILED"
        assert "errno=54" in caplog.text
        assert "secret-fixture" not in caplog.text

        cursor = Mock(
            cursor_data={
                "revision": 1,
                "reason": "ERROR",
                "diagnostic": "READ_FAILED",
                "errors": 4,
            },
            state="UNKNOWN",
            last_success_at=None,
            next_poll_at=datetime.now(UTC),
        )
        db = Mock()
        credentials = Mock()
        credentials.all.return_value = []
        db.execute = AsyncMock(side_effect=[credentials, [(account, "示例", cursor)]] * 4)
        item = (await monitor_page(db)).items[0]
        assert item.failure_detail == "读取直播状态失败"
        assert item.consecutive_failures == 4
        cursor.cursor_data["diagnostic"] = "NO_RESPONSE"
        for platform in ("bilibili", "douyin"):
            account.platform = platform
            item = (await monitor_page(db)).items[0]
            assert item.failure_detail == "未及时取得直播状态"
            assert item.state == "UNKNOWN"
            assert item.next_poll_at == cursor.next_poll_at
        cursor.cursor_data["diagnostic"] = "secret-fixture"
        assert (await monitor_page(db)).items[0].failure_detail is None

    asyncio.run(exercise())
