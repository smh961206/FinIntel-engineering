"""AT-057，合成作品翻页经 PublicationPoll 重新排队。仅读取，不模拟游标提交。"""

import asyncio
from typing import Literal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.auth.platform_credentials import Platform
from finintel.collection.monitor_dispatch import MonitorDeferred, MonitorLimits
from finintel.collection.publication_poll import PublicationPoll, PublicationSource
from finintel.db.models import PlatformAccount
from finintel.db.session import Database
from monitor_fixture import build


@pytest.mark.parametrize(
    ("platform", "source"),
    [
        ("douyin", "douyin_post"),
        ("bilibili", "bili_video"),
        ("bilibili", "bili_opus"),
    ],
)
def test_incremental_page_requeues_between_live_and_history(
    platform: Platform, source: PublicationSource
) -> None:
    async def run() -> None:
        dispatch, lease = await build(
            MonitorLimits(1, 10, 60, 0, 5), platform=platform, clock=lambda: 0.0
        )
        # 仅替代数据库资格查询，保留实际作品入口、会话复核和共享调度。
        db = MagicMock(spec=Database)
        db.session.return_value.__aenter__.return_value.scalar = AsyncMock(return_value=True)
        pages = PublicationPoll(db, dispatch)

        def account() -> PlatformAccount:
            return PlatformAccount(
                id=uuid4(),
                creator_id=uuid4(),
                platform=platform,
                external_uid=str(uuid4()),
                room_binding_revision=0,
                publication_enabled=True,
            )

        author, other = account(), account()
        started, release = asyncio.Event(), asyncio.Event()
        sent: list[str] = []

        async def first(_: bytes) -> str:
            sent.append("first")
            started.set()
            await release.wait()
            return "cursor-1"

        async def history(_: bytes) -> str:
            sent.append("history")
            return "old"

        async def live(kind: Literal["live", "stream"]) -> None:
            async def read(_: bytes) -> None:
                sent.append(kind)

            await dispatch.request(
                author.id, kind, lease, read, guard=AsyncMock(), save_limit=AsyncMock()
            )

        async def scan() -> None:
            assert await pages.read_page(author, source, lease, first) == "cursor-1"

            async def failed(_: bytes) -> str:
                sent.append("failed")
                raise TimeoutError

            with pytest.raises(TimeoutError):
                await pages.read_page(author, source, lease, failed)

        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            group.create_task(scan())
            await started.wait()
            # 让较早到达的回溯参与竞争，检验入口确实传递了 history。
            older = group.create_task(pages.read_page(other, source, lease, history, history=True))
            group.create_task(live("live"))
            group.create_task(live("stream"))
            await asyncio.sleep(0)
            with pytest.raises(MonitorDeferred):
                await pages.read_page(author, source, lease, first)
            release.set()

        assert older.result() == "old"
        assert sent == ["first", "stream", "live", "failed", "history"]

        # 失败页释放了同账号同来源的名额，下一次显式重试可以进入。
        retry = AsyncMock(return_value="cursor-2")
        assert await pages.read_page(author, source, lease, retry) == "cursor-2"
        retry.assert_awaited_once_with(b"fixture")

    asyncio.run(run())
