"""AT-059，串行抖音会话与本人交接使用真代码，浏览器打开与页面响应使用替身。"""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.douyin_scan import LOGIN
from finintel.auth.douyin_session import DouyinSession
from finintel.auth.handoff import Binding, Rejected
from finintel.auth.poll_errors import VerificationStopped
from finintel.collection.live_poll import Changed
from finintel.collection.monitor_dispatch import MonitorDeferred, MonitorLimits, Source
from monitor_fixture import build

STATE = json.dumps(
    {"cookies": [{"name": "sessionid", "value": "fixture", "domain": ".douyin.com"}], "origins": []}
).encode()
PROFILE = LOGIN + "user/fixture"
LIVE = LOGIN + "aweme/v1/web/user/profile/other/"
POST = LOGIN + "aweme/v1/web/aweme/post/"


@pytest.mark.parametrize("first", ["live", "douyin_post"])
@pytest.mark.parametrize(
    "mode", ["original", "retry", "disabled", "cancel", "timeout", "no_control"]
)
def test_one_handoff_with_distinct_response_targets(first: Source, mode: str) -> None:
    async def run() -> None:
        lane, lease = await build(MonitorLimits(2, 10, 60, 0, 5), platform="douyin", state=STATE)
        session = DouyinSession(Mock(), Path("unused"))
        session.require_lease = True
        session.verification.observations = asyncio.Queue()
        account = uuid4()
        other: Source = "live" if first == "douyin_post" else "douyin_post"
        endpoints = {"live": LIVE, "douyin_post": POST}
        entered, queued, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        visits: list[tuple[str, bool]] = []
        received: list[str] = []
        disabled = False
        observer = Mock()
        observer.guard = AsyncMock()
        if mode == "cancel":
            observer.guard.side_effect = Rejected(403)
        elif mode == "timeout":
            observer.guard.side_effect = TimeoutError

        async def visit(
            ctx: object, url: str, endpoint: str, *, allow_home: bool
        ) -> dict[str, object] | None:
            assert url == PROFILE
            visits.append((endpoint, allow_home))
            if endpoint == endpoints[first] and allow_home:
                entered.set()
                if mode == "no_control":
                    await release.wait()
                    raise VerificationStopped("没有可操作控件")
                await session._handoff(observer, identity=False)
                if mode == "retry":
                    return None
            return {"target": endpoint}

        async def request(source: Source) -> None:
            async def guard() -> None:
                if source == other and disabled:
                    raise Changed

            async def read(state: bytes) -> dict[str, object]:
                if source == other:
                    queued.set()
                return await session.read(state, PROFILE, endpoints[source])

            result = await lane.request(
                account, source, lease, read, guard=guard, save_limit=AsyncMock()
            )
            assert result["target"] == endpoints[source]
            received.append(source)

        with (
            patch.object(session.account, "open", AsyncMock(return_value=Mock(pages=[]))),
            patch.object(session, "_visit", side_effect=visit),
        ):
            owner = asyncio.create_task(request(first))
            await entered.wait()
            waiting = asyncio.create_task(request(other))
            await queued.wait()
            assert len(session.pending) == 2
            assert visits == [(endpoints[first], True)]
            assert received == []
            disabled = mode == "disabled"
            if mode == "no_control":
                assert session.verification.id is None
                release.set()
            else:
                await session.verification.available.wait()
                key = session.verification.id
                assert key
                client = Binding(owner=uuid4(), proof="1" * 64)
                session.verification.access(key, client, claim=True)
                with pytest.raises(Rejected):
                    session.verification.access(
                        key, Binding(owner=uuid4(), proof="2" * 64), claim=True
                    )
            results = await asyncio.gather(owner, waiting, return_exceptions=True)
            if mode in ("cancel", "timeout", "no_control"):
                assert isinstance(results[0], VerificationStopped)
                assert isinstance(results[1], MonitorDeferred)
                assert received == []
                with pytest.raises(MonitorDeferred):
                    await request(other)
                assert visits == [(endpoints[first], True)]
            elif disabled:
                assert results[0] is None
                assert isinstance(results[1], Changed)
                assert received == [first]
                assert visits == [(endpoints[first], True)]
            else:
                assert results[0] is None
                assert results[1] is None
                assert received == [first, other]
                expected = [(endpoints[first], True)]
                if mode == "retry":
                    expected.append((endpoints[first], False))
                assert visits == [*expected, (endpoints[other], True)]
        actions = session.verification.observations
        phases = [actions.get_nowait()[1] for _ in range(actions.qsize())]
        if mode == "no_control":
            assert phases == []
        else:
            final = "incomplete" if mode in ("cancel", "timeout") else "checking"
            assert phases == ["pending", "claimed", final]
        assert session.verification.id is None
        assert not session.pending

    asyncio.run(asyncio.wait_for(run(), 3))
