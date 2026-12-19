"""抖音身份复核的上下文隔离与脱敏分类，不访问真实平台。"""

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from playwright.async_api import Browser

from finintel.auth.browser import identity_diagnostic
from finintel.auth.douyin_scan import LOGIN, InvalidObservation
from finintel.auth.douyin_session import SELF, DouyinSession
from finintel.auth.poll_errors import PollTemporary


class ReusedProfile:
    def __init__(self, key: bytes) -> None:
        self.key: bytes | None = key
        self.context: object | None = SimpleNamespace(pages=[])
        self.closed = 0
        self.opened = 0

    async def close(self) -> None:
        self.context = None
        self.key = None
        self.closed += 1

    async def open(self, browser: object, path: Path, saved: object) -> object:
        if self.context is None:
            self.opened += 1
            self.context = SimpleNamespace(pages=[])
        return self.context


def test_identity_verification_rotates_douyin_context() -> None:
    async def exercise() -> None:
        state = json.dumps(
            {
                "cookies": [
                    {
                        "name": "sessionid",
                        "value": "fixture",
                        "domain": ".douyin.com",
                    }
                ],
                "origins": [],
            }
        ).encode()
        profile = ReusedProfile(hashlib.sha256(state).digest())
        session = DouyinSession(cast(Browser, object()), Path("/tmp/fixture.sock"))
        session.account = profile  # type: ignore[assignment]

        async with session._use(state, identity=True):
            assert profile.closed == 1
            assert profile.opened == 1

        # 普通业务读取继续复用同一上下文；只有身份复核需要主动换新。
        async with session._use(state):
            assert profile.closed == 1
            assert profile.opened == 1

        async with session._use(state, identity=True):
            assert profile.closed == 2
            assert profile.opened == 2

    asyncio.run(exercise())


def test_identity_diagnostic_uses_fixed_codes() -> None:
    assert identity_diagnostic("douyin", {"status_code": 0}) == "user_missing"
    assert (
        identity_diagnostic("douyin", {"status_code": 0, "user": {"uid": "1"}}) == "sec_uid_invalid"
    )
    assert (
        identity_diagnostic(
            "douyin", {"status_code": 0, "user": {"uid": "1", "sec_uid": "fixture"}}
        )
        == "valid"
    )
    assert InvalidObservation("extra_page").reason == "extra_page"
    assert InvalidObservation("secret value").reason == "unknown"


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (PollTemporary("NO_RESPONSE"), "no_response"),
        (InvalidObservation("extra_page"), "extra_page"),
    ],
)
def test_identity_read_retries_one_missing_response(
    failure: OSError, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        class Context:
            async def __aenter__(self) -> object:
                return object()

            async def __aexit__(self, *args: object) -> None:
                return None

        state = b"fixture"
        session = DouyinSession(cast(Browser, object()), Path("/tmp/fixture.sock"))

        def use(_state: bytes | None, *, identity: bool = False) -> Context:
            return Context()

        setattr(session, "_use", use)  # noqa: B010
        calls: list[bool] = []

        async def visit(
            ctx: object, url: str, endpoint: str | None, *, allow_home: bool
        ) -> dict[str, object]:
            calls.append(allow_home)
            if len(calls) == 1:
                raise failure
            return {"status_code": 0}

        setattr(session, "_visit", visit)  # noqa: B010
        assert await session.read(state, LOGIN, SELF) == {"status_code": 0}
        assert calls == [True, False]
        assert f"douyin_identity stage=retry reason={reason}" in caplog.text

    asyncio.run(exercise())
