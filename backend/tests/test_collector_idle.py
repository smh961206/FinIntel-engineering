"""离线检查监控空转、凭据恢复和请求所需的浏览器状态。"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.browser import BrowserAdapter
from finintel.auth.live_endpoints import BILI_LIVE
from finintel.auth.platform_credentials import Platform
from finintel.collection.live_poll import POLL_CONCURRENCY, LivePoll
from finintel.db.models import MonitorCursor, PlatformAccount


def _state(value: str, *, origin: str = "https://passport.bilibili.com") -> bytes:
    return json.dumps(
        {
            "cookies": [
                {"name": "SESSDATA", "value": value, "domain": ".bilibili.com", "path": "/"},
                {"name": "other", "value": "fixture", "domain": BILI_LIVE, "path": "/"},
            ],
            "origins": [{"origin": origin, "localStorage": [{"name": "ui", "value": "fixture"}]}],
        }
    ).encode()


def test_bili_primary_and_backup_do_not_restore_page_storage_or_share_cookies() -> None:
    async def exercise() -> None:
        response = Mock(status=200, headers={}, json=AsyncMock(return_value={"code": 0}))
        contexts = [
            Mock(request=Mock(get=AsyncMock(return_value=response)), close=AsyncMock())
            for _ in range(2)
        ]
        browser = Mock(new_context=AsyncMock(side_effect=contexts))
        adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
        states = [_state("first"), _state("second")]
        with patch("finintel.auth.browser.browser_proxy") as proxy:
            await adapter.play_status("123", states[0])
            await adapter.play_backup("456", states[1])
        assert proxy.call_count == browser.new_context.await_count == 2
        for index, ctx in enumerate(contexts):
            assert proxy.call_args_list[index].kwargs["only_host"] == BILI_LIVE.encode()
            options = browser.new_context.await_args_list[index].kwargs
            assert options["storage_state"] == {
                "cookies": json.loads(states[index])["cookies"],
                "origins": [],
            }
            assert options["proxy"] is proxy.return_value.__aenter__.return_value
            assert options["service_workers"] == "block"
            assert not options["accept_downloads"]
            assert ctx.request.get.await_args.kwargs["max_redirects"] == 0
            ctx.new_page.assert_not_called()
            ctx.close.assert_awaited_once()

    asyncio.run(exercise())


def test_browser_pages_keep_storage_and_play_probe_checks_it_before_projecting() -> None:
    async def exercise() -> None:
        ctx = Mock(route=AsyncMock(), route_web_socket=AsyncMock(), close=AsyncMock())
        browser = Mock(new_context=AsyncMock(return_value=ctx))
        adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
        state = _state("fixture")
        async with adapter.context("bilibili", state):
            assert browser.new_context.await_args.kwargs["storage_state"] == json.loads(state)
        with patch("finintel.auth.browser.browser_proxy") as proxy:
            for invalid in (_state(""), _state("fixture", origin="https://www.douyin.com")):
                with pytest.raises(OSError, match="直播状态读取失败"):
                    await adapter.play_status("123", invalid)
            proxy.assert_not_called()
        browser.new_context.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_saturated_monitor_rechecks_after_one_second_without_queries(platform: Platform) -> None:
    async def exercise() -> None:
        database = MagicMock()
        async with asyncio.TaskGroup() as group:
            poller = LivePoll(database, Mock(), Mock(), platform, background=group)
            for _ in range(POLL_CONCURRENCY):
                poller.poll_tasks[uuid4()] = group.create_task(asyncio.sleep(0))
            assert await poller.tick() == 1.0
            database.session.assert_not_called()
            poller.poll_tasks.popitem()
            rows = Mock()
            rows.all.return_value = []
            database.session.return_value.__aenter__.return_value.execute = AsyncMock(
                return_value=rows
            )
            assert await poller.tick() == 5
            database.session.assert_called_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_only_paused_monitors_need_credential_recovery_lookup(platform: Platform) -> None:
    async def exercise() -> None:
        now = datetime.now(UTC)
        account = PlatformAccount(id=uuid4(), platform=platform, room_binding_revision=3)
        cursor = MonitorCursor(cursor_data={"revision": 3}, next_poll_at=now + timedelta(minutes=1))
        database = MagicMock()
        db = database.session.return_value.__aenter__.return_value
        rows = Mock()
        rows.all.return_value = [(account, cursor)]
        db.execute = AsyncMock(return_value=rows)
        db.scalar = AsyncMock(side_effect=[None, None, None, None, now, now])
        poller = LivePoll(database, Mock(), Mock(), platform)
        with patch.object(poller, "poll") as request:
            # 普通空闲轮次只查账号和平台限频，不涉及授权恢复。
            assert await poller.tick() == 5
            db.execute.assert_awaited_once()
            db.scalar.assert_awaited_once()
            assert "monitor_cursors" in str(db.scalar.await_args.args[0])
            cursor.cursor_data.update(reason="VERIFY", diagnostic="SESSION_VERIFY")
            cursor.next_poll_at = None
            await poller.tick()
            assert db.scalar.await_count == 3
            request.assert_not_awaited()
            await poller.tick()
            assert db.scalar.await_count == 5
            request.assert_awaited_once_with(account)
            # 平台限频优先于恢复。
            await poller.tick()
            assert db.scalar.await_count == 6
            request.assert_awaited_once()

    asyncio.run(exercise())


def test_shared_identity_pauses_one_platform_then_resumes_all_due_accounts() -> None:
    """复现三个账号共用抖音身份时的暂停。另一平台继续调度，身份恢复后原平台逐个追赶。"""

    async def exercise() -> None:
        now = datetime.now(UTC)

        def group(
            platform: Platform, tasks: asyncio.TaskGroup
        ) -> tuple[LivePoll, list[PlatformAccount], list[MonitorCursor]]:
            accounts = [
                PlatformAccount(id=uuid4(), platform=platform, room_binding_revision=3)
                for _ in range(3)
            ]
            cursors = [
                MonitorCursor(
                    cursor_data={"revision": 3},
                    state="OFFLINE",
                    next_poll_at=now - timedelta(seconds=5),
                )
                for _ in accounts
            ]
            database = MagicMock()
            db = database.session.return_value.__aenter__.return_value
            rows = Mock()
            rows.all.return_value = list(zip(accounts, cursors, strict=True))
            db.execute = AsyncMock(return_value=rows)
            db.scalar = AsyncMock(return_value=None)
            if platform == "douyin":
                cursors[0].state = "UNKNOWN"
                cursors[0].cursor_data.update(
                    reason="VERIFY", diagnostic="SESSION_VERIFY", last_known="OFFLINE"
                )
                cursors[0].next_poll_at = None
                # 每轮先查平台限频。首轮无可用身份，次轮开始已通过身份复核。
                db.scalar.side_effect = [None, None, None, now, None, now]
            return LivePoll(database, Mock(), Mock(), platform, background=tasks), accounts, cursors

        async def resume(
            poller: LivePoll, accounts: list[PlatformAccount], cursors: list[MonitorCursor]
        ) -> None:
            seen = []

            async def observed(account: PlatformAccount) -> None:
                seen.append(account.id)
                cursor = cursors[accounts.index(account)]
                cursor.cursor_data = {"revision": 3}
                cursor.next_poll_at = now + timedelta(minutes=1)
                cursor.state = "OFFLINE"

            with patch.object(poller, "poll", side_effect=observed):
                for _ in range(2):
                    await poller.tick()
                    assert 0 < len(poller.poll_tasks) <= POLL_CONCURRENCY
                    await asyncio.gather(*poller.poll_tasks.values())
            assert sorted(seen) == sorted(account.id for account in accounts)
            assert all(cursor.state == "OFFLINE" for cursor in cursors)

        async with asyncio.TaskGroup() as tasks:
            douyin, accounts, cursors = group("douyin", tasks)
            with patch.object(douyin, "poll") as poll:
                assert await douyin.tick() == 5
                assert not douyin.poll_tasks
                poll.assert_not_awaited()
            await resume(*group("bilibili", tasks))
            assert cursors[0].state == "UNKNOWN"
            await resume(douyin, accounts, cursors)

    asyncio.run(exercise())
