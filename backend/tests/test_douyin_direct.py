"""抖音受控签名直连的离线请求、错误边界与页面回退契约。"""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qsl, urlsplit

import pytest
from playwright.async_api import Browser

from finintel.auth.browser import BrowserAdapter
from finintel.auth.douyin_ab_sign import a_bogus_sign
from finintel.auth.douyin_direct import (
    APP_USER_AGENT,
    ENTER_ENDPOINT,
    REFLOW_ENDPOINT,
    STATUS_ENDPOINT,
    WEB_USER_AGENT,
    DirectFallback,
    DouyinDirect,
    _cookie_header,
)
from finintel.auth.gateway import DIRECT_CHALLENGE_HEADER, DIRECT_STATUS_HEADER, Request
from finintel.auth.poll_errors import Limited, PollTemporary

STATE = json.dumps(
    {
        "cookies": [
            {
                "name": "sessionid",
                "value": "session-fixture",
                "domain": ".douyin.com",
                "path": "/",
            },
            {
                "name": "msToken",
                "value": "ms-fixture",
                "domain": ".douyin.com",
                "path": "/",
            },
            {
                "name": "foreign",
                "value": "must-not-leave",
                "domain": ".example.invalid",
                "path": "/",
            },
        ],
        "origins": [],
    },
    separators=(",", ":"),
).encode()
SIGNATURE = "S" * 80


def response(payload: dict[str, object], status: int = 200) -> tuple[dict[str, str], bytes]:
    return (
        {
            "content-type": "application/json; charset=utf-8",
            DIRECT_STATUS_HEADER: str(status),
        },
        json.dumps(payload).encode(),
    )


def test_a_bogus_matches_pinned_upstream_golden_vector() -> None:
    query = (
        "aid=6383&app_name=douyin_web&live_id=1&device_platform=web&language=zh-CN"
        "&browser_language=zh-CN&browser_platform=Win32&browser_name=Chrome"
        "&browser_version=116.0.0.0&web_rid=352031498645&msToken="
    )
    assert a_bogus_sign(query, WEB_USER_AGENT, timestamp_ms=1700000000000) == (
        "E7mhBmg6mEVNgf6X56KLfY3q6AF3YI2I0HViMD2f6nvwqL39HMYD9exoIBGvXKWjwG/"
        "-IeYjy4hbO3xprQAjM36UHWwEUdQ2mgWkKl5Q5I0j53iruyRDntmF4vj3SFlm5XNAEOk0y75rKb70Wo"
        "qe-vIlO62-zo0/9Xu="
    )
    for bad_query, bad_agent in (("", WEB_USER_AGENT), (query, "")):
        with pytest.raises(ValueError, match="must not be empty"):
            a_bogus_sign(bad_query, bad_agent)


def test_web_enter_request_uses_signed_fixed_query_and_only_douyin_cookie() -> None:
    async def check() -> None:
        seen_query: list[str] = []

        def signer(query: str, user_agent: str) -> str:
            assert user_agent == WEB_USER_AGENT
            seen_query.append(query)
            return SIGNATURE

        async def send(request: Request) -> tuple[dict[str, str], bytes]:
            assert request.direct is True
            assert request.platform == "douyin"
            assert request.headers["referer"] == "https://live.douyin.com/220"
            assert request.headers["user-agent"] == WEB_USER_AGENT
            assert "sessionid=session-fixture" in request.headers["cookie"]
            assert "msToken=ms-fixture" in request.headers["cookie"]
            assert "foreign" not in request.headers["cookie"]
            url = urlsplit(request.url)
            assert request.url.startswith(ENTER_ENDPOINT + "?")
            assert url.fragment == ""
            assert url.query.endswith("&a_bogus=" + SIGNATURE)
            assert seen_query == [url.query.removesuffix("&a_bogus=" + SIGNATURE)]
            params = dict(parse_qsl(url.query, keep_blank_values=True))
            assert params == {
                "aid": "6383",
                "app_name": "douyin_web",
                "live_id": "1",
                "device_platform": "web",
                "language": "zh-CN",
                "browser_language": "zh-CN",
                "browser_platform": "Win32",
                "browser_name": "Chrome",
                "browser_version": "116.0.0.0",
                "web_rid": "220",
                "msToken": "ms-fixture",
                "a_bogus": SIGNATURE,
            }
            assert seen_query[0] == (
                "aid=6383&app_name=douyin_web&live_id=1&device_platform=web"
                "&language=zh-CN&browser_language=zh-CN&browser_platform=Win32"
                "&browser_name=Chrome&browser_version=116.0.0.0&web_rid=220"
                "&msToken=ms-fixture"
            )
            return response({"status_code": 0, "data": {"data": [{"status": 2}]}})

        direct = DouyinDirect(Path("/private/tmp/egress.sock"), signer=signer, send=send)
        payload = await direct.enter("220", STATE)
        assert payload["status_code"] == 0

    asyncio.run(check())


def test_cookie_header_skips_unusable_entries_but_requires_valid_session() -> None:
    state = json.dumps(
        {
            "cookies": [
                {"name": "", "value": "unrelated", "domain": ".douyin.com", "path": "/"},
                {
                    "name": "sessionid",
                    "value": "session-fixture",
                    "domain": ".douyin.com",
                    "path": "/",
                },
                {
                    "name": "broken",
                    "value": "not;safe",
                    "domain": ".douyin.com",
                    "path": "/",
                },
                {"name": "msToken", "value": "ms-fixture", "domain": ".douyin.com", "path": "/"},
            ],
            "origins": [],
        }
    ).encode()
    header, ms_token = _cookie_header(state)
    assert header == "sessionid=session-fixture; msToken=ms-fixture"
    assert ms_token == "ms-fixture"
    assert "unrelated" not in header
    assert "not;safe" not in header

    no_session = json.dumps(
        {
            "cookies": [
                {"name": "", "value": "unrelated", "domain": ".douyin.com", "path": "/"},
                {
                    "name": "msToken",
                    "value": "ms-fixture",
                    "domain": ".douyin.com",
                    "path": "/",
                },
            ],
            "origins": [],
        }
    ).encode()
    with pytest.raises(DirectFallback, match=r"^state$"):
        _cookie_header(no_session)


def test_status_and_reflow_use_their_official_hosts_and_user_agents() -> None:
    async def check() -> None:
        seen: list[tuple[str, str]] = []

        def signer(query: str, user_agent: str) -> str:
            seen.append((query, user_agent))
            return SIGNATURE

        async def send(request: Request) -> tuple[dict[str, str], bytes]:
            query = dict(parse_qsl(urlsplit(request.url).query))
            assert query["a_bogus"] == SIGNATURE
            assert request.headers["referer"] == "https://live.douyin.com/"
            if request.url.startswith(STATUS_ENDPOINT):
                assert query["user_ids"] == "123"
                assert seen[-1][1] == WEB_USER_AGENT
            else:
                assert request.url.startswith(REFLOW_ENDPOINT)
                assert query["room_id"] == "55"
                assert query["sec_user_id"] == "sec-fixture"
                assert query["verifyFp"] == "verify_hwj52020_7szNlAB7_pxNY_48Vh_ALKF_GA1Uf3yteoOY"
                assert query["version_code"] == "99.99.99"
                assert seen[-1][1] == APP_USER_AGENT
            return response({"status_code": 0, "data": {}})

        direct = DouyinDirect(Path("/private/tmp/egress.sock"), signer=signer, send=send)
        assert (await direct.status("123", STATE))["status_code"] == 0
        assert (await direct.reflow("55", "sec-fixture", STATE))["status_code"] == 0
        assert [agent for _, agent in seen] == [WEB_USER_AGENT, APP_USER_AGENT]
        assert seen[0][0] == "user_ids=123&aid=6383&distribution_scenes=254&channel=test"
        assert seen[1][0] == (
            "room_id=55&sec_user_id=sec-fixture&live_id=1&type_id=0&app_id=1128"
            "&verifyFp=verify_hwj52020_7szNlAB7_pxNY_48Vh_ALKF_GA1Uf3yteoOY"
            "&version_code=99.99.99"
        )

    asyncio.run(check())


def test_reflow_retries_one_transient_business_rejection_then_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def check() -> None:
        replies = iter(
            [
                response({"status_code": 5}),
                response({"status_code": 0, "data": {"room": {}}}),
            ]
        )
        signatures: list[str] = []
        sleeps = AsyncMock()

        def signer(query: str, _: str) -> str:
            signatures.append(query)
            return SIGNATURE

        async def send(_: Request) -> tuple[dict[str, str], bytes]:
            return next(replies)

        direct = DouyinDirect(
            Path("/private/tmp/egress.sock"), signer=signer, send=send, sleep=sleeps
        )
        assert await direct.reflow("55", "sec-fixture", STATE) == {
            "status_code": 0,
            "data": {"room": {}},
        }
        assert len(signatures) == 2
        sleeps.assert_awaited_once_with(2.0)

        # 第二次仍为业务拒绝时只回退，不继续重放；其他固定失败也不重试。
        for payload, reason, retry in (
            ({"status_code": 5}, "business", True),
            ({"status_code": 0, "verify_required": True}, "challenge", False),
        ):
            calls = 0
            sleeps = AsyncMock()

            async def reject(
                _: Request, current: dict[str, object] = payload
            ) -> tuple[dict[str, str], bytes]:
                nonlocal calls
                calls += 1
                return response(current)

            failing = DouyinDirect(
                Path("/private/tmp/egress.sock"),
                signer=lambda _q, _u: SIGNATURE,
                send=reject,
                sleep=sleeps,
            )
            with pytest.raises(DirectFallback, match=r"^" + reason + r"$"):
                await failing.reflow("55", "sec-fixture", STATE)
            assert calls == (2 if retry else 1)
            assert sleeps.await_count == (1 if retry else 0)

    asyncio.run(check())
    assert "kind=reflow retry=1" in caplog.text
    assert SIGNATURE not in caplog.text


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        (
            {"content-type": "application/json", DIRECT_STATUS_HEADER: "401"},
            b"{}",
            DirectFallback,
        ),
        (
            {"content-type": "application/json", DIRECT_STATUS_HEADER: "403"},
            b"{}",
            DirectFallback,
        ),
        (
            {"content-type": "application/json", DIRECT_STATUS_HEADER: "400"},
            b"{}",
            DirectFallback,
        ),
        (
            {
                "content-type": "application/json",
                DIRECT_STATUS_HEADER: "200",
                DIRECT_CHALLENGE_HEADER: "1",
            },
            b'{"status_code":0}',
            DirectFallback,
        ),
        (
            {"content-type": "text/html", DIRECT_STATUS_HEADER: "200"},
            b"<html></html>",
            DirectFallback,
        ),
        (
            {"content-type": "application/json", DIRECT_STATUS_HEADER: "200"},
            b"not-json",
            DirectFallback,
        ),
        (
            {"content-type": "application/json", DIRECT_STATUS_HEADER: "200"},
            b'{"status_code":5}',
            DirectFallback,
        ),
        (
            {"content-type": "application/json", DIRECT_STATUS_HEADER: "200"},
            b'{"status_code":0,"verify_required":true}',
            DirectFallback,
        ),
        (
            {"content-type": "application/json", DIRECT_STATUS_HEADER: "429", "retry-after": "12"},
            b"{}",
            Limited,
        ),
        (
            {"content-type": "application/json", DIRECT_STATUS_HEADER: "503"},
            b"{}",
            PollTemporary,
        ),
        (
            {"content-type": "application/json"},
            b"{}",
            DirectFallback,
        ),
    ],
)
def test_direct_rejection_is_bounded_and_classified_without_fallback_inside_client(
    headers: dict[str, str], body: bytes, expected: type[BaseException]
) -> None:
    async def check() -> None:
        async def send(_: Request) -> tuple[dict[str, str], bytes]:
            return headers, body

        direct = DouyinDirect(
            Path("/private/tmp/egress.sock"), signer=lambda _q, _u: SIGNATURE, send=send
        )
        with pytest.raises(expected) as caught:
            await direct.enter("220", STATE)
        if isinstance(caught.value, Limited):
            assert caught.value.delay == 12
        if isinstance(caught.value, PollTemporary):
            assert caught.value.reason == "SERVER_ERROR"

    asyncio.run(check())


def test_transport_and_signature_failures_never_expose_inputs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def check() -> None:
        async def failed(_: Request) -> tuple[dict[str, str], bytes]:
            raise OSError("secret transport text")

        direct = DouyinDirect(
            Path("/private/tmp/egress.sock"), signer=lambda _q, _u: SIGNATURE, send=failed
        )
        with pytest.raises(DirectFallback, match=r"^transport$"):
            await direct.enter("220", STATE)
        for bad in ("too-short", "X" * 79 + "\n", "X" * 79 + "&" + "Y" * 79):
            bad_direct = DouyinDirect(
                Path("/private/tmp/egress.sock"), signer=lambda _q, _u, v=bad: v, send=failed
            )
            with pytest.raises(DirectFallback, match=r"^signature$"):
                await bad_direct.enter("220", STATE)

    asyncio.run(check())
    assert "session-fixture" not in caplog.text
    assert "ms-fixture" not in caplog.text
    assert SIGNATURE not in caplog.text
    assert "secret transport text" not in caplog.text


def test_invalid_state_and_non_json_response_are_not_treated_as_offline() -> None:
    async def check() -> None:
        direct = DouyinDirect(
            Path("/private/tmp/egress.sock"),
            signer=lambda _q, _u: SIGNATURE,
            send=AsyncMock(return_value=response({"status_code": 0})),
        )
        with pytest.raises(DirectFallback, match=r"^state$"):
            await direct.enter("220", b"{}")

    asyncio.run(check())


def test_browser_adapter_prefers_direct_then_falls_back_on_rejection_or_schema() -> None:
    async def check() -> None:
        reply = [response({"status_code": 0, "data": [{"user_live": []}]})]

        async def send(_: Request) -> tuple[dict[str, str], bytes]:
            result = reply[0]
            if isinstance(result, BaseException):
                raise result
            return result

        direct = DouyinDirect(
            Path("/private/tmp/egress.sock"), signer=lambda _q, _u: SIGNATURE, send=send
        )
        adapter = BrowserAdapter(
            Mock(spec=Browser),
            resolve=None,
            intercept=Path("/private/tmp/egress.sock"),
            douyin_direct=direct,
        )
        adapter.douyin.read = AsyncMock(return_value={"browser": "status"})
        adapter._get = AsyncMock(return_value={"browser": "status"})
        assert (await adapter.douyin_status("123", STATE))["status_code"] == 0
        adapter.douyin.read.assert_not_awaited()

        reply[0] = response({"status_code": 0, "data": {"unexpected": True}})
        assert await adapter.douyin_status("123", STATE) == {"browser": "status"}
        adapter._get.assert_awaited_once()
        adapter._get.reset_mock()

        reply[0] = response({"status_code": 0, "data": {"data": [{"status": 4}]}})
        adapter.douyin.read.reset_mock()
        assert (await adapter.douyin_enter("220", STATE))["status_code"] == 0
        adapter.douyin.read.assert_not_awaited()

        reply[0] = response(
            {
                "status_code": 0,
                "data": {
                    "room": {
                        "id": 55,
                        "status": 2,
                        "owner": {"sec_uid": "sec-target", "web_rid": "220"},
                    }
                },
            }
        )
        assert (await adapter.douyin_reflow("55", "sec-target", STATE))["status_code"] == 0
        adapter._get.assert_not_awaited()

        reply[0] = (
            {"content-type": "application/json", DIRECT_STATUS_HEADER: "403"},
            b"{}",
        )
        adapter._get.return_value = {"browser": "reflow"}
        assert await adapter.douyin_reflow("55", "sec-target", STATE) == {"browser": "reflow"}
        adapter._get.assert_awaited_once()

    asyncio.run(check())


def test_browser_adapter_logs_only_fixed_reason_when_fallback_also_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def check() -> None:
        async def rejected(_: Request) -> tuple[dict[str, str], bytes]:
            return {"content-type": "application/json", DIRECT_STATUS_HEADER: "403"}, b"{}"

        direct = DouyinDirect(
            Path("/private/tmp/egress.sock"), signer=lambda _q, _u: SIGNATURE, send=rejected
        )
        adapter = BrowserAdapter(
            Mock(spec=Browser),
            resolve=None,
            intercept=Path("/private/tmp/egress.sock"),
            douyin_direct=direct,
        )
        adapter.douyin.read = AsyncMock(side_effect=OSError("browser private text"))
        with pytest.raises(OSError, match="browser private text"):
            await adapter.douyin_enter("220", STATE)

    asyncio.run(check())
    assert "source=direct outcome=fallback reason=http_403" in caplog.text
    assert "session-fixture" not in caplog.text
    assert SIGNATURE not in caplog.text
