"""受控出口只允许固定的只读请求。"""

import asyncio
import json
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlencode

import h11
import pytest

from finintel.auth.challenge_images import ImagePermissions, digest
from finintel.auth.gateway import (
    DIRECT_CHALLENGE_HEADER,
    DIRECT_STATUS_HEADER,
    Request,
    direct_permitted,
    fetch,
    permitted,
    request_bytes,
)
from finintel.auth.verification_followup import (
    CSRF_HEADER,
    FORM,
    ORIGIN,
    PASSPORT_SCRIPT,
    SCRIPTS,
    followup,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://space.bilibili.com/123/follow",
        "https://api.bilibili.com/x/web-interface/nav/../write",
        "https://api.bilibili.com/x/web-interface/%6eav",
        "https://api.bilibili.com/x/web-interface/nav#fragment",
        "https://api.bilibili.com/x/web-interface/nav\r\nCookie: bad",
        "https://s1.hdslb.com/index.html",
        "https://www.douyin.com/",
        "https://b23.tv/a",
    ],
)
def test_denied_before_dns(url: str) -> None:
    resolver = AsyncMock()
    with pytest.raises(ValueError, match=r"^$"):
        asyncio.run(fetch(Request(platform="bilibili", url=url), resolver))
    resolver.assert_not_called()


def test_asset_cannot_receive_cookie_or_override_host() -> None:
    req = Request(
        platform="bilibili",
        url="https://s1.hdslb.com/static/login.js",
        resource="asset",
        headers={
            "cookie": "fixture",
            "authorization": "fixture",
            "host": "wrong.invalid",
            "referer": "https://passport.bilibili.com/login?private=fixture",
            "x-forwarded-for": "fixture",
        },
    )
    raw = request_bytes(req, h11.Connection(h11.CLIENT))
    assert b"fixture" not in raw
    assert b"wrong.invalid" not in raw
    assert b"host: s1.hdslb.com" in raw
    assert b"referer:" not in raw


def test_only_identity_and_read_endpoints() -> None:
    assert permitted("bilibili", "https://passport.bilibili.com/x/passport-login/web/qrcode/poll")
    assert permitted("bilibili", "https://space.bilibili.com/91")
    assert permitted("douyin", "https://www.douyin.com/user/test-user")
    assert not permitted("douyin", "https://www.douyin.com/user/test-user/follow")
    assert not permitted("douyin", "https://www.douyin.com/aweme/v1/web/commit/follow/")


def test_avatar_download_has_no_browser_headers() -> None:
    url = "https://i0.hdslb.com/bfs/face/" + "a" * 40 + ".jpg"
    assert not permitted("bilibili", url)
    req = Request(
        platform="bilibili",
        url=url,
        resource="avatar",
        headers={
            "cookie": "test",
            "referer": "https://www.bilibili.com",
            "origin": "https://www.bilibili.com",
            "user-agent": "example",
        },
    )
    raw = request_bytes(req, h11.Connection(h11.CLIENT)).lower()
    assert b"host: i0.hdslb.com" in raw
    assert not any(k in raw for k in (b"cookie:", b"referer:", b"origin:", b"user-agent:"))
    for bad in (
        url.replace("com/", "com@other.example/"),
        url.replace("https:", "http:"),
        url.replace("i0.hdslb.com", "127.0.0.1"),
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(
                Request(platform="bilibili", url=bad, resource="avatar"), h11.Connection(h11.CLIENT)
            )


def test_douyin_challenge_get_only_from_home() -> None:
    url = "https://verify.snssdk.com/captcha/get?test=1"
    headers = {"origin": "https://www.douyin.com", "cookie": "private"}
    req = Request(platform="douyin", url=url, headers=headers, scope="a" * 32)
    raw = request_bytes(req, h11.Connection(h11.CLIENT))
    assert raw.startswith(b"GET /captcha/get?test=1 ")
    assert b"private" not in raw
    assert not permitted("douyin", url)
    for bad in (
        url.replace("get", "verify"),
        url.replace("get", "get/other"),
        url.replace("snssdk.com", "snssdk.com.example"),
        url.replace("https:", "http:"),
        url + "#fragment",
        url.replace("/get", "/%67et"),
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(
                Request(platform="douyin", url=bad, headers=headers), h11.Connection(h11.CLIENT)
            )
    for other in (
        Request(platform="bilibili", url=url, headers=headers),
        Request(platform="douyin", url=url),
        Request(platform="douyin", url=url, headers={"origin": "https://example.invalid"}),
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(other, h11.Connection(h11.CLIENT))


def test_image_permissions_only_once_in_original_context() -> None:
    images = ImagePermissions()
    url = "https://static.byteimg.com/fixture.png?test=1"
    wrong = "https://static.byteimg.com.example/fixture.png"
    images.replace("a", json.dumps([url, wrong]).encode())
    assert not images.take("b", url)
    assert not images.take("a", wrong)
    assert not images.take("a", url + "2")
    assert images.take("a", url)
    assert not images.take("a", url)
    assert not permitted("douyin", url)
    images.replace("a", json.dumps([url]).encode())
    images.replace("a", b"{}")
    assert not images.take("a", url)


def test_manual_submission_cannot_use_generic_routes_or_replay() -> None:
    req = Request(
        platform="douyin",
        url="https://verify.snssdk.com/captcha/verify",
        scope="b" * 32,
        headers={
            "origin": "https://www.douyin.com",
            "content-type": "application/json",
            "cookie": "private",
        },
        submission="e30=",
    )
    raw = request_bytes(req, h11.Connection(h11.CLIENT))
    assert raw.startswith(b"POST /captcha/verify ")
    assert raw.endswith(b"{}")
    assert b"private" not in raw
    for change in ({"submission": None}, {"url": "https://www.douyin.com/"}, {"scope": None}):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(req.model_copy(update=change), h11.Connection(h11.CLIENT))
    grants = ImagePermissions()
    resolver = AsyncMock()
    with pytest.raises(ValueError, match=r"^$"):
        asyncio.run(fetch(req, resolver, grants))
    resolver.assert_not_called()
    grants.mark_delivery("fixture")
    assert grants.consume_delivery("fixture")
    assert not grants.consume_delivery("fixture")


@pytest.mark.parametrize("body", [b"{}", b"{"])
def test_verify_close_reset_preserves_only_complete_response(body: bytes) -> None:
    scope = "b" * 32
    req = Request(
        platform="douyin",
        url="https://verify.snssdk.com/captcha/verify",
        scope=scope,
        headers={"origin": "https://www.douyin.com", "content-type": "application/json"},
        submission="e30=",
    )
    images = ImagePermissions()
    images.mark_delivery(scope)
    reader = AsyncMock()
    reader.read.side_effect = [b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n" + body, b""]
    writer = Mock(spec=asyncio.StreamWriter)
    writer.get_extra_info.return_value = ("1.1.1.1", 443)
    writer.wait_closed.side_effect = ConnectionResetError()
    with patch("asyncio.open_connection", return_value=(reader, writer)):
        result = fetch(req, AsyncMock(return_value=("1.1.1.1",)), images)
        if body == b"{}":
            assert asyncio.run(result) == ({}, body)
        else:
            with pytest.raises(h11.RemoteProtocolError):
                asyncio.run(result)
    writer.write.assert_called_once()
    writer.close.assert_called_once()
    assert not images.consume_delivery(scope)


def test_followup_is_scoped_short_lived_and_not_reusable() -> None:
    grants = ImagePermissions()
    grants.finish_submission("one", b'{"code":500,"message":"success"}')
    assert not grants.take_followup("one", FORM)
    with patch("time.monotonic", return_value=1):
        grants.finish_submission("one", b'{"code":201,"message":"success"}')
        assert not grants.take_followup("other", FORM)
        assert grants.take_followup("one", FORM)
        assert not grants.take_followup("one", FORM)
        assert grants.take_followup("one", next(iter(SCRIPTS)))
    with patch("time.monotonic", return_value=11):
        assert not grants.take_followup("one", list(SCRIPTS)[1])


def test_followup_asset_exact_match() -> None:
    host = "static.invalid"
    url = "https://" + host + "/fixture.js"
    key = digest(host + "/fixture.js").hex()
    with patch.dict(SCRIPTS, {key: digest(host).hex()}):
        assert followup("douyin", url) == key
        assert followup("douyin", url + "?param=1") is None
        assert followup("douyin", url.replace(host, "other.invalid")) is None
        assert followup("bilibili", url) is None
        assert followup("douyin", url.replace("https:", "http:")) is None


@pytest.mark.parametrize(
    "case",
    [
        "accepted",
        "close_reset",
        "origin",
        "header",
        "status",
        "wildcard",
        "both_wildcards",
        "duplicate",
        "post_mismatch",
    ],
)
def test_followup_form_requires_origin_permission(
    case: str, caplog: pytest.LogCaptureFixture
) -> None:
    accepted = case in {"accepted", "close_reset", "wildcard", "both_wildcards"}
    scope = "b" * 32
    req = Request(
        platform="douyin",
        scope=scope,
        url="https://verify.zijieapi.com/unit-test/",
        headers={
            "origin": ORIGIN,
            CSRF_HEADER: "test-value",
            "content-type": "application/x-www-form-urlencoded",
        },
        submission="YT1i",
    )
    grants = ImagePermissions()
    grants.finish_submission(scope, b'{"code":201,"msg":"success"}')

    def fixture(response: bytes) -> tuple[AsyncMock, Mock]:
        reader = AsyncMock()
        reader.read.side_effect = [response, b""]
        writer = Mock(spec=asyncio.StreamWriter)
        writer.get_extra_info.return_value = ("1.1.1.1", 443)
        return reader, writer

    origin = ORIGIN if case != "origin" else "https://other.invalid"
    header = CSRF_HEADER if case != "header" else "x-other"
    if case in {"wildcard", "both_wildcards", "post_mismatch"}:
        origin = "*"
    if case == "both_wildcards":
        header = "*"
    if case == "duplicate":
        origin += "\r\nAccess-Control-Allow-Origin: *"
    status = 403 if case == "status" else 200 if origin == "*" else 204
    post_origin = "https://other.invalid" if case == "post_mismatch" else origin
    pre = fixture(
        (
            f"HTTP/1.1 {status} No Content\r\nAccess-Control-Allow-Origin: {origin}\r\n"
            f"Access-Control-Allow-Headers: {header}\r\n\r\n"
        ).encode()
    )
    if case == "close_reset":
        pre[1].wait_closed.side_effect = ConnectionResetError()
    post = fixture(
        (
            f"HTTP/1.1 200 OK\r\nAccess-Control-Allow-Origin: {post_origin}\r\n"
            "Set-Cookie: private\r\nContent-Length: 2\r\n\r\n{}"
        ).encode()
    )
    resolver = AsyncMock(return_value=("1.1.1.1",))
    with (
        patch("finintel.auth.gateway.followup", return_value=FORM),
        patch("finintel.auth.egress.followup", return_value=FORM),
        patch("asyncio.open_connection", side_effect=[pre, post]),
    ):
        for name in ("cookie", "Authorization", "proxy-authorization"):
            credentialed = req.model_copy(update={"headers": {**req.headers, name: "secret"}})
            with pytest.raises(ValueError, match=r"^$"):
                asyncio.run(fetch(credentialed, resolver, grants))
        resolver.assert_not_called()
        if accepted:
            headers, body = asyncio.run(fetch(req, resolver, grants))
            assert headers["access-control-allow-origin"] == post_origin
            assert body == b"{}"
            assert "set-cookie" not in headers
            wire = post[1].write.call_args.args[0]
            assert wire.startswith(b"POST ")
            assert wire.endswith(b"a=b")
            assert b"test-value" in wire
            assert b"secret" not in wire
        elif case == "post_mismatch":
            with pytest.raises(OSError, match="跨域"):
                asyncio.run(fetch(req, resolver, grants))
            post[1].write.assert_called_once()
        else:
            with pytest.raises(OSError, match="跨域"):
                asyncio.run(fetch(req, resolver, grants))
            post[1].write.assert_not_called()
            expected = {"status": "http_403", "duplicate": "origin_mismatch"}.get(
                case, case + "_mismatch"
            )
            assert "preflight=" + expected in caplog.text
        assert "test-value" not in caplog.text
        options = pre[1].write.call_args.args[0]
        assert options.startswith(b"OPTIONS ")
        assert b"test-value" not in options
        assert not grants.take_followup(scope, FORM)


def test_home_script_requires_exact_form_reference() -> None:
    url = "https://fixture.zijieapi.com/web/index.js"
    grants = ImagePermissions()
    body = json.dumps({"data": {"script": url}}).encode()
    assert not grants.grant_home_script("one", body)
    grants.finish_submission("one", b'{"code":201,"message":"success"}')
    assert not grants.grant_home_script("one", body)
    assert grants.take_followup("one", FORM)
    assert not grants.grant_home_script("one", b'{"data": {}}')
    assert not grants.grant_home_script(
        "one", json.dumps([url, url.replace("index", "index.2")]).encode()
    )
    assert grants.grant_home_script("one", body)
    assert not grants.take_followup("one", digest(url.replace("index", "index.3")).hex())
    assert not grants.take_followup("other", digest(url).hex())
    assert grants.take_followup("one", digest(url).hex())
    assert not grants.take_followup("one", digest(url).hex())
    req = Request(platform="douyin", scope="a" * 32, url=url, headers={"cookie": "private"})
    raw = request_bytes(req, h11.Connection(h11.CLIENT))
    assert raw.startswith(b"GET /web/index.js ")
    assert b"private" not in raw
    for bad in (
        url + "?v=1",
        url.replace(".com/", ".com.invalid/"),
        url.replace("/web/", "/../web/"),
        url.replace("https://", "https://user@"),
        url.replace("index.js", "index.json"),
    ):
        assert followup("douyin", bad) is None
    with pytest.raises(ValueError, match=r"^$"):
        request_bytes(req.model_copy(update={"submission": "YT1i"}), h11.Connection(h11.CLIENT))


CHUNK = "https://lf-ucenter-web.yhgfb-cn-static.com/obj/passport-fe/@web/part~1.js"


def test_passport_script_is_not_a_general_asset() -> None:
    assert not permitted("douyin", CHUNK)
    assert followup("douyin", CHUNK) == PASSPORT_SCRIPT
    assert followup("bilibili", CHUNK) is None
    for bad in (
        CHUNK + "?",
        CHUNK + "?v=2",
        CHUNK + "#x",
        CHUNK.replace("https://", "http://"),
        CHUNK.replace("https://", "https://other@"),
        CHUNK.replace(".com/", ".com:443/"),
        CHUNK.replace(".com/", ".com.invalid/"),
        CHUNK.replace("/obj/", "/../"),
        CHUNK.replace("/obj/", "//"),
        CHUNK.replace("/obj/", "/%2f/"),
        CHUNK.replace("passport", "other"),
        CHUNK.replace("@web", "website"),
        CHUNK.replace(".js", ".json"),
    ):
        assert followup("douyin", bad) is None
    req = Request(platform="douyin", scope="c" * 32, url=CHUNK)
    for change in (
        {"scope": None},
        {"headers": {"origin": "https://other.invalid"}},
        {"submission": "e30="},
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(req.model_copy(update=change), h11.Connection(h11.CLIENT))


def test_passport_scripts_require_valid_entry_and_same_current_grant() -> None:
    scope = "c" * 32
    entry = "https://fixture.zijieapi.com/web/index.js"
    grants = ImagePermissions()
    resolver = AsyncMock(return_value=("1.1.1.1",))
    req = Request(
        platform="douyin",
        scope=scope,
        url=CHUNK,
        headers={"cookie": "private", "authorization": "private"},
    )
    wires: list[bytes] = []

    def connection(*args: object, **kwargs: object) -> tuple[AsyncMock, Mock]:
        reader = AsyncMock()
        reader.read.side_effect = [
            b"HTTP/1.1 200 OK\r\nContent-Type: text/javascript\r\n"
            b"Set-Cookie: private\r\nContent-Length: 2\r\n\r\njs",
            b"",
        ]
        writer = Mock(spec=asyncio.StreamWriter)
        writer.get_extra_info.return_value = ("1.1.1.1", 443)
        writer.write.side_effect = wires.append
        return reader, writer

    async def run() -> None:
        grants.finish_submission(scope, b'{"code":201,"msg":"success"}')
        assert grants.take_followup(scope, FORM)
        assert grants.grant_home_script(scope, json.dumps([entry]).encode())
        with pytest.raises(ValueError, match=r"^$"):
            await fetch(req, resolver, grants)
        resolver.assert_not_called()
        await fetch(req.model_copy(update={"url": entry}), resolver, grants)
        with pytest.raises(ValueError, match=r"^$"):
            await fetch(req.model_copy(update={"scope": "d" * 32}), resolver, grants)
        chunks = [req.model_copy(update={"url": CHUNK.replace("~1", f"~{i}")}) for i in range(4)]
        replies = await asyncio.gather(*(fetch(r, resolver, grants) for r in chunks[:3]))
        assert replies == [({"content-type": "text/javascript"}, b"js")] * 3
        for denied in (req, chunks[3]):
            with pytest.raises(ValueError, match=r"^$"):
                await fetch(denied, resolver, grants)
        assert len(wires) == 4
        assert all(wire.startswith(b"GET ") and b"private" not in wire for wire in wires)
        grants.replace(scope, b"{}")
        with pytest.raises(ValueError, match=r"^$"):
            await fetch(req, resolver, grants)

    with patch("asyncio.open_connection", side_effect=connection):
        asyncio.run(run())


def test_douyin_nested_avatar_is_anonymous_and_requires_explicit_purpose() -> None:
    url = "https://p3-pc.douyinpic.com/aweme/100x100/avatar-group/" + "a" * 48 + ".jpeg?x=1"
    for size in ("100x100", "720x720"):
        req = Request(
            platform="douyin",
            resource="avatar",
            url=url.replace("100x100", size),
            headers={"cookie": "private", "referer": "https://www.douyin.com/"},
        )
        raw = request_bytes(req, h11.Connection(h11.CLIENT)).lower()
        assert b"host: p3-pc.douyinpic.com" in raw
        assert b"cookie:" not in raw
        assert b"referer:" not in raw
    for bad in (
        url.replace("avatar-group", ".."),
        url.replace("avatar-group", "avatar-group/extra"),
        url.replace("avatar-group", "avatar%2fgroup"),
        url.replace("jpeg", "html"),
        url.replace("com/", "com.example/"),
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(Request(platform="douyin", url=bad), h11.Connection(h11.CLIENT))


DIRECT_SIGNATURE = "S" * 80


def direct_enter_url() -> str:
    query = urlencode(
        [
            ("aid", "6383"),
            ("app_name", "douyin_web"),
            ("live_id", "1"),
            ("device_platform", "web"),
            ("language", "zh-CN"),
            ("browser_language", "zh-CN"),
            ("browser_platform", "Win32"),
            ("browser_name", "Chrome"),
            ("browser_version", "116.0.0.0"),
            ("web_rid", "220"),
            ("msToken", ""),
        ]
    )
    return f"https://live.douyin.com/webcast/room/web/enter/?{query}&a_bogus={DIRECT_SIGNATURE}"


def direct_reflow_url() -> str:
    query = urlencode(
        [
            ("room_id", "55"),
            ("sec_user_id", "sec-fixture"),
            ("live_id", "1"),
            ("type_id", "0"),
            ("app_id", "1128"),
            ("verifyFp", "verify_hwj52020_7szNlAB7_pxNY_48Vh_ALKF_GA1Uf3yteoOY"),
            ("version_code", "99.99.99"),
        ]
    )
    return f"https://webcast.amemv.com/webcast/room/reflow/info/?{query}&a_bogus={DIRECT_SIGNATURE}"


def direct_request(url: str | None = None) -> Request:
    return Request(
        platform="douyin",
        url=url or direct_enter_url(),
        headers={
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9",
            "referer": "https://live.douyin.com/220",
            "user-agent": "fixture-agent",
            "cookie": "sessionid=fixture",
        },
        direct=True,
    )


def test_direct_path_is_separate_from_general_permissions() -> None:
    url = direct_enter_url()
    assert direct_permitted(url)
    assert not permitted("douyin", url)
    raw = request_bytes(direct_request(), h11.Connection(h11.CLIENT))
    assert raw.startswith(b"GET /webcast/room/web/enter/?")
    assert b"referer: https://live.douyin.com/220\r\n" in raw
    assert b"cookie: sessionid=fixture\r\n" in raw

    reflow = direct_reflow_url()
    assert direct_permitted(reflow)
    assert not direct_permitted(reflow.replace("&version_code=99.99.99", ""))
    assert not direct_permitted(reflow + "&other=x")

    with pytest.raises(ValueError, match=r"^$"):
        request_bytes(
            Request(
                platform="douyin",
                url=url,
                headers={"user-agent": "a", "referer": "https://live.douyin.com/220"},
            ),
            h11.Connection(h11.CLIENT),
        )
    for bad in (
        url.replace("live.douyin.com", "live.douyin.com.example"),
        url.replace("https://", "http://"),
        url.replace("/enter/", "/enter/%2e/"),
        url.replace("&a_bogus=", "&other=x&a_bogus="),
        url + "&a_bogus=" + DIRECT_SIGNATURE,
        url.replace("&a_bogus=" + DIRECT_SIGNATURE, ""),
        url + "#fragment",
        url.replace("https://live.douyin.com/", "https://user@live.douyin.com/"),
    ):
        assert not direct_permitted(bad)
    base_headers = dict(direct_request().headers)
    for headers in (
        {**base_headers, "origin": "https://live.douyin.com"},
        {**base_headers, "referer": "https://live.douyin.com/221"},
        {key: value for key, value in base_headers.items() if key != "user-agent"},
        {key: value for key, value in base_headers.items() if key != "referer"},
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(
                Request(platform="douyin", url=url, headers=headers, direct=True),
                h11.Connection(h11.CLIENT),
            )
    hostile = direct_request().model_copy(
        update={"headers": {**base_headers, "host": "evil.invalid"}}
    )
    assert b"evil.invalid" not in request_bytes(hostile, h11.Connection(h11.CLIENT))
    for change in (
        {"platform": "bilibili"},
        {"scope": "a" * 32},
        {"submission": "e30="},
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(direct_request().model_copy(update=change), h11.Connection(h11.CLIENT))


def test_direct_fetch_keeps_only_safe_error_status_and_never_set_cookie() -> None:
    with patch(
        "finintel.auth.gateway.read_signed",
        new=AsyncMock(
            return_value=(
                429,
                [
                    (b"Content-Type", b"application/json; charset=utf-8"),
                    (b"Retry-After", b"12"),
                    (b"Set-Cookie", b"private=secret"),
                    (b"X-Vc-Bdturing-Parameters", b"private-ticket"),
                ],
                b"{}",
            )
        ),
    ) as reader:
        headers, body = asyncio.run(fetch(direct_request(), AsyncMock(return_value=("1.1.1.1",))))
    reader.assert_awaited_once()
    assert reader.await_args is not None
    assert "connection" not in reader.await_args.args[1]
    assert body == b"{}"
    assert headers[DIRECT_STATUS_HEADER] == "429"
    assert headers[DIRECT_CHALLENGE_HEADER] == "1"
    assert headers["retry-after"] == "12"
    assert headers["content-type"].startswith("application/json")
    assert "set-cookie" not in headers
    assert all("private" not in value for value in headers.values())


def test_normal_gateway_still_rejects_non_success_without_status_disclosure() -> None:
    reader = AsyncMock()
    reader.read.side_effect = [
        b"HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}",
        b"",
    ]
    writer = Mock(spec=asyncio.StreamWriter)
    writer.get_extra_info.return_value = ("1.1.1.1", 443)
    req = Request(
        platform="douyin",
        url="https://live.douyin.com/webcast/distribution/check_user_live_status/?user_ids=1",
    )
    with (
        patch("asyncio.open_connection", return_value=(reader, writer)),
        pytest.raises(OSError, match="平台未返回成功响应"),
    ):
        asyncio.run(fetch(req, AsyncMock(return_value=("1.1.1.1",))))
