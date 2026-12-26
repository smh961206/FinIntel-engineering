"""抖音身份复核的上下文隔离与脱敏分类，不访问真实平台。"""

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock, patch

import pytest
from playwright.async_api import Browser

from finintel.auth.browser import identity_diagnostic
from finintel.auth.douyin_scan import LOGIN, InvalidObservation
from finintel.auth.douyin_session import (
    ENTER,
    IDENTITY_BODY_SECONDS,
    IDENTITY_FETCH,
    IDENTITY_FETCH_SECONDS,
    IDENTITY_OBSERVE_SECONDS,
    IDENTITY_PENDING_SECONDS,
    SELF,
    DouyinSession,
    challenge_deadline,
    identity_payload_ready,
    is_identity_endpoint,
    observe_seconds,
    open_official_challenge,
    same_read_target,
)
from finintel.auth.live_endpoints import REFERER
from finintel.auth.platform_sessions import DOUYIN_IDENTITY_TIMEOUT, SessionBlocked, Unauthorized
from finintel.auth.poll_errors import (
    EnterUnavailable,
    Limited,
    PollTemporary,
    VerificationStopped,
    verification_detail,
)
from finintel.auth.read_timeouts import DOUYIN_NAVIGATION_TIMEOUT, SCAN_PROXY_TIMEOUT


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
    ("failure", "expected", "cancel_at_close"),
    [
        (None, PollTemporary, False),
        (PollTemporary("SERVER_ERROR"), PollTemporary, False),
        (EnterUnavailable("ENTER_REJECTED"), EnterUnavailable, False),
        (Limited("19"), Limited, False),
        (Unauthorized(), Unauthorized, False),
        (VerificationStopped("private"), VerificationStopped, False),
        (OSError("private"), OSError, False),
        (Limited("19"), Limited, True),
        (Unauthorized(), Unauthorized, True),
        (VerificationStopped("private"), VerificationStopped, True),
        (EnterUnavailable("ENTER_REJECTED"), EnterUnavailable, True),
    ],
)
def test_shared_live_read_preserves_poll_outcome(
    failure: Exception | None,
    expected: type[Exception],
    cancel_at_close: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def exercise() -> None:
        state = (
            b'{"cookies":[{"name":"sessionid","value":"fixture","domain":".douyin.com"}],'
            b'"origins":[]}'
        )
        session = DouyinSession(cast(Browser, object()), Path("/tmp/fixture.sock"))
        session.account = ReusedProfile(hashlib.sha256(state).digest())  # type: ignore[assignment]
        started, release, closing = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def visit(*args: object, **kwargs: object) -> None:
            started.set()
            await release.wait()
            assert failure is not None
            try:
                raise failure
            finally:
                if cancel_at_close:
                    closing.set()
                    await asyncio.Event().wait()

        monkeypatch.setattr(session, "_visit", visit)
        async with asyncio.timeout(2):
            owner = asyncio.create_task(session.read(state, REFERER + "123", ENTER))
            await started.wait()
            waiter = asyncio.create_task(session.read(state, REFERER + "123", ENTER))
            await asyncio.sleep(0)
            if failure is None:
                owner.cancel()
            else:
                release.set()
                if cancel_at_close:
                    await closing.wait()
                    owner.cancel()
            original, received = await asyncio.gather(owner, waiter, return_exceptions=True)
        assert not session.pending
        if failure is None or cancel_at_close:
            assert isinstance(original, asyncio.CancelledError)
        else:
            assert original is failure
        if failure is None:
            assert isinstance(received, PollTemporary)
            assert received.reason == "NETWORK_INTERRUPTED"
        assert type(received) is expected
        assert received is not original
        assert "private" not in str(received)
        if isinstance(failure, (PollTemporary, EnterUnavailable)):
            assert isinstance(received, (PollTemporary, EnterUnavailable))
            assert received.reason == failure.reason
        if isinstance(received, Limited):
            assert received.delay == 19

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (PollTemporary("NO_RESPONSE"), "no_response"),
        (PollTemporary("NAV_TIMEOUT"), "nav_timeout"),
        (PollTemporary("NETWORK_INTERRUPTED"), "network_interrupted"),
        (PollTemporary("SERVER_ERROR"), "server_error"),
        (InvalidObservation("extra_page"), "extra_page"),
    ],
)
def test_identity_read_retries_temporary_failure_once(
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


def test_challenge_deadline_waits_for_controls_after_verify_signal() -> None:
    assert challenge_deadline(10.0, 12.0) == 20.0
    assert challenge_deadline(10.0, 25.0) == 25.0


def test_identity_homepage_reopens_official_challenge_when_controls_missing() -> None:
    assert open_official_challenge(blocked=True, resumed=False, allow_home=True)
    assert not open_official_challenge(blocked=True, resumed=True, allow_home=True)
    assert not open_official_challenge(blocked=True, resumed=False, allow_home=False)
    assert not open_official_challenge(blocked=False, resumed=False, allow_home=True)


def test_verification_detail_uses_fixed_codes() -> None:
    assert verification_detail(VerificationStopped("未出现可操作的抖音验证控件")) == (
        "controls_missing"
    )
    assert verification_detail(VerificationStopped("本人验证未完成")) == "incomplete"
    assert verification_detail(VerificationStopped("private")) == "stopped"


def test_identity_observe_window_covers_slow_homepage() -> None:
    assert observe_seconds(enter=False, identity=True) == IDENTITY_OBSERVE_SECONDS
    assert IDENTITY_OBSERVE_SECONDS == 26.0
    assert IDENTITY_PENDING_SECONDS == 10.0
    assert IDENTITY_FETCH_SECONDS > SCAN_PROXY_TIMEOUT
    assert observe_seconds(enter=True, identity=False) == 26.0
    assert observe_seconds(enter=False, identity=False) == 15.0
    # 两次导航、自发请求、延迟、补读和正文收尾都须放进同一轮复核。
    assert (
        2
        * (
            DOUYIN_NAVIGATION_TIMEOUT
            + IDENTITY_OBSERVE_SECONDS
            + IDENTITY_PENDING_SECONDS
            + IDENTITY_FETCH_SECONDS
            + IDENTITY_BODY_SECONDS
        )
        < DOUYIN_IDENTITY_TIMEOUT
    )


def test_same_read_target_ignores_query_and_trailing_slash() -> None:
    assert same_read_target(SELF + "?device=1", SELF)
    assert same_read_target(SELF.rstrip("/"), SELF)
    assert not same_read_target(SELF.replace("www.douyin.com", "evil.example"), SELF)
    assert not same_read_target(LOGIN + "aweme/v1/web/user/profile/other/", SELF)
    assert is_identity_endpoint(SELF)
    assert is_identity_endpoint(SELF.rstrip("/"))
    assert not is_identity_endpoint(LOGIN + "aweme/v1/web/user/profile/other/")
    assert not is_identity_endpoint(None)
    assert "/aweme/v1/web/user/profile/self/" in IDENTITY_FETCH
    assert "same-origin" in IDENTITY_FETCH
    assert "redirect" in IDENTITY_FETCH
    assert "aid" in IDENTITY_FETCH
    assert "6383" in IDENTITY_FETCH
    assert identity_payload_ready({"status_code": 0, "user": {"uid": "123", "sec_uid": "fixture"}})
    assert identity_payload_ready({"status_code": 0, "user": {"uid": 123, "sec_uid": "fixture"}})
    assert identity_payload_ready(
        {"status_code": 0, "user": {}, "data": {"user": {"uid": 123, "sec_uid": "fixture"}}}
    )
    assert not identity_payload_ready({"status_code": 0, "user": {"uid": 0, "sec_uid": "x"}})
    assert not identity_payload_ready({"status_code": False, "user": {"uid": 1, "sec_uid": "x"}})
    assert not identity_payload_ready({"status_code": 8, "user": {"uid": "123", "sec_uid": "x"}})
    assert not identity_payload_ready({"status_code": 0})


@pytest.mark.parametrize(
    ("url", "endpoint", "allowed"),
    [
        (LOGIN, SELF, True),
        (LOGIN, SELF + "?other=1", False),
        (LOGIN + "user/fixture", SELF, False),
        (LOGIN, LOGIN + "aweme/v1/web/user/profile/other/", False),
    ],
)
def test_official_challenge_before_lease_is_for_exact_identity_only(
    url: str,
    endpoint: str,
    allowed: bool,
) -> None:
    async def exercise() -> None:
        session = DouyinSession(Mock(), Path("/tmp/fixture.sock"))
        session.require_lease = True
        ctx = Mock()
        page = Mock()
        ctx.new_page = AsyncMock(return_value=page)
        page.goto = AsyncMock(return_value=Mock(status=200))
        page.close = AsyncMock()
        observer = Mock(invalid=False, pending=False, first_failure=None)
        observer.challenge_target = AsyncMock(return_value=None)

        def receive(event: str, callback: object) -> None:
            if event != "response" or not callable(callback):
                return
            response = Mock(
                url=endpoint,
                status=200,
                from_service_worker=False,
                frame=page.main_frame,
                headers={"x-vc-bdturing-parameters": "challenge"},
            )
            response.request.method = "GET"
            response.request.redirected_from = None
            callback(response)

        page.on.side_effect = receive
        with (
            patch("finintel.auth.douyin_session.DouyinScan", return_value=observer),
            patch("finintel.auth.douyin_session.observe_seconds", return_value=0.05),
            patch("finintel.auth.douyin_session.CHALLENGE_RENDER_SECONDS", 0.01),
            patch.object(session, "_official_challenge", AsyncMock()) as challenge,
        ):
            if allowed:
                assert await session._visit(ctx, url, endpoint, allow_home=True) is None
                challenge.assert_awaited_once_with(ctx, identity=True)
            else:
                with pytest.raises(SessionBlocked, match="MISSING"):
                    await session._visit(ctx, url, endpoint, allow_home=True)
                challenge.assert_not_awaited()

    asyncio.run(exercise())


@pytest.mark.parametrize("hanging", ["evaluate", "body"])
def test_identity_fetch_and_body_do_not_exhaust_entire_check(hanging: str) -> None:
    async def exercise() -> None:
        session = DouyinSession(Mock(), Path("/tmp/fixture.sock"))
        ctx, page = Mock(), Mock()
        ctx.new_page = AsyncMock(return_value=page)
        page.goto = AsyncMock(return_value=Mock(status=200))
        page.close = AsyncMock()
        observer = Mock(invalid=False, pending=False, first_failure=None)
        observer.challenge_target = AsyncMock(return_value=None)
        wait = AsyncMock(side_effect=asyncio.Event().wait)
        page.evaluate = AsyncMock(side_effect=lambda _: None)

        async def hang(_script: str) -> None:
            await wait()

        if hanging == "evaluate":
            page.evaluate = AsyncMock(side_effect=hang)
        else:

            def receive(event: str, callback: object) -> None:
                if event != "response" or not callable(callback):
                    return
                response = Mock(
                    url=SELF,
                    status=200,
                    from_service_worker=False,
                    frame=page.main_frame,
                    headers={"content-type": "application/json"},
                )
                response.request.method = "GET"
                response.request.redirected_from = None
                response.json = wait
                callback(response)

            page.on.side_effect = receive

        with (
            patch("finintel.auth.douyin_session.DouyinScan", return_value=observer),
            patch("finintel.auth.douyin_session.observe_seconds", return_value=0.05),
            patch("finintel.auth.douyin_session.IDENTITY_FETCH_SECONDS", 0.05),
            patch("finintel.auth.douyin_session.IDENTITY_BODY_SECONDS", 0.05),
            pytest.raises(PollTemporary) as caught,
        ):
            await session._visit(ctx, LOGIN, SELF, allow_home=True)
        assert caught.value.reason == "NO_RESPONSE"
        wait.assert_awaited_once()
        page.close.assert_awaited_once()

    asyncio.run(asyncio.wait_for(exercise(), 1))


@pytest.mark.parametrize("case", ["slow_body", "slow_dispatch", "limit", "expired"])
@pytest.mark.parametrize("slow_close", [False, True])
def test_identity_headers_received_within_fetch_window_are_not_lost(
    case: str, slow_close: bool
) -> None:
    """页面补读与响应事件交错。已收到的限制不能被紧随的普通响应覆盖。"""

    async def exercise() -> None:
        session = DouyinSession(Mock(), Path("/tmp/fixture.sock"))
        ctx, page = Mock(), Mock()
        ctx.new_page = AsyncMock(return_value=page)
        page.goto = AsyncMock(return_value=Mock(status=200))
        closing = asyncio.Event()
        page.close = AsyncMock(side_effect=closing.wait if slow_close else None)
        observer = Mock(invalid=False, pending=False, first_failure=None)
        observer.challenge_target = AsyncMock(return_value=None)
        payload = {"status_code": 0, "user": {"uid": "1", "sec_uid": "fixture"}}

        async def read_body() -> dict[str, object]:
            if case == "slow_body":
                await asyncio.sleep(0.09)
            return payload

        async def evaluate(_: str) -> None:
            callback = next(
                call.args[1] for call in page.on.call_args_list if call.args[0] == "response"
            )
            response = Mock(
                url=SELF,
                from_service_worker=False,
                frame=page.main_frame,
                headers={"content-type": "application/json", "retry-after": "73"},
                request=Mock(method="GET", redirected_from=None),
            )
            if case in ("limit", "expired"):
                response.status = 429 if case == "limit" else 401
                callback(response)
            callback(
                Mock(
                    url=SELF,
                    status=200,
                    from_service_worker=False,
                    frame=page.main_frame,
                    headers={"content-type": "application/json"},
                    request=Mock(method="GET", redirected_from=None),
                    json=read_body,
                )
            )
            if case == "slow_dispatch":
                # 回调先到，页面脚本返回时已耗尽观察窗。
                await asyncio.Event().wait()

        page.evaluate = AsyncMock(side_effect=evaluate)
        with (
            patch("finintel.auth.douyin_session.DouyinScan", return_value=observer),
            patch("finintel.auth.douyin_session.observe_seconds", return_value=0.02),
            patch("finintel.auth.douyin_session.IDENTITY_FETCH_SECONDS", 0.05),
            patch("finintel.auth.douyin_session.IDENTITY_BODY_SECONDS", 0.5),
        ):
            visit = session._visit(ctx, LOGIN, SELF, allow_home=True)
            if case == "limit":
                with pytest.raises(Limited) as caught:
                    await visit
                assert caught.value.delay == 73
            elif case == "expired":
                with pytest.raises(Unauthorized):
                    await visit
            else:
                assert await visit == payload
        if slow_close:
            assert session.page_cleanup.pending(page)
            waiter = asyncio.create_task(session.page_cleanup.drain())
            await asyncio.sleep(0)
            assert not waiter.done()
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert session.page_cleanup.pending(page)
        closing.set()
        await session.page_cleanup.drain()
        assert not session.page_cleanup.pending(page)
        page.evaluate.assert_awaited_once()
        page.close.assert_awaited_once()

    asyncio.run(asyncio.wait_for(exercise(), 2))
