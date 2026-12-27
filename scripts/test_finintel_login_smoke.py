#!/usr/bin/env -S python3 -IB
"""本机 FinIntel 登录与只读冒烟。仅在授权后从交互终端直接运行，无参数。

执行用 backend/.venv/bin/python -IB scripts/test_finintel_login_smoke.py。
离线用 backend/.venv/bin/python -B -m pytest -q scripts/test_finintel_login_smoke.py。
"""

import getpass
import json
import logging
import re
import sys
import warnings
from contextlib import closing
from dataclasses import dataclass
from http.cookies import SimpleCookie
from uuid import UUID

import httpx

ORIGIN = "http://127.0.0.1:8080"
SESSION = "/api/v1/session"
LOGIN = SESSION + "/login"
READS = (
    ("live", "/api/v1/live-sessions?limit=1", "id"),
    ("tasks", "/api/v1/tasks?limit=1", "id"),
    ("usage", "/api/v1/external-services/usage?limit=1", "reservation_id"),
)


@dataclass(frozen=True, repr=False)
class Session:
    authenticated: bool
    password_required: bool
    csrf: str
    cookie: str


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError


def _read(client: httpx.Client, step: str, request: httpx.Request) -> bytes:
    allowed = {("GET", "/"), ("GET", SESSION), ("POST", LOGIN)}
    allowed.update(("GET", path) for _, path, _ in READS)
    _require(
        any(
            request.method == method and str(request.url) == ORIGIN + path
            for method, path in allowed
        )
    )
    with closing(client.send(request, stream=True)) as response:
        print(f"{step}_status={response.status_code}", flush=True)
        _require(response.status_code == 200)
        mime = "text/html" if step == "page" else "application/json"
        _require(response.headers.get("content-type", "").split(";")[0].strip() == mime)
        _require(response.headers.get("content-encoding", "identity") == "identity")
        if request.url.path in (SESSION, LOGIN):
            directives = response.headers.get("cache-control", "").lower().split(",")
            _require(any(value.strip() == "no-store" for value in directives))
            (header,) = response.headers.get_list("set-cookie")
            jar = SimpleCookie()
            jar.load(header)
            _require(len(jar) == 1 and len(client.cookies) == 1)
            cookie = jar["finintel_session"]
            _require(bool(cookie["httponly"]) and cookie["samesite"].lower() == "strict")
            _require(cookie["path"] == "/" and not cookie["domain"] and not cookie["secure"])
            _require(bool(cookie.value) and cookie.value == client.cookies.get("finintel_session"))
        else:
            _require("set-cookie" not in response.headers)
        body = bytearray()
        for chunk in response.iter_bytes():
            _require(len(body) + len(chunk) <= 256 * 1024)
            body.extend(chunk)
        return bytes(body)


def _session(client: httpx.Client, step: str, request: httpx.Request) -> Session:
    data = json.loads(_read(client, step, request))
    authenticated, required = data["authenticated"], data["password_required"]
    csrf = data["csrf_token"]
    cookie = client.cookies["finintel_session"]
    _require(type(authenticated) is bool and type(required) is bool)
    _require(authenticated or required)
    _require(isinstance(csrf, str) and re.fullmatch("[0-9a-f]{64}", csrf) is not None)
    return Session(authenticated, required, csrf, cookie)


def _check(client: httpx.Client) -> None:
    page = _read(client, "page", client.build_request("GET", "/")).decode("utf-8")
    _require("<title>FinIntel</title>" in page and 'id="root"' in page)
    _require("FinIntel 本地财经情报研究终端" in page)
    current = _session(client, "session", client.build_request("GET", SESSION))
    print(
        f"authenticated={current.authenticated} password_required={current.password_required}",
        flush=True,
    )
    if not current.authenticated:
        # 禁止 getpass 在无法禁用回显时降级为明文输入。失败、限流和超时均不重试。
        password = getpass.getpass("FININTEL_PASSWORD_READY\n", stream=sys.stderr)
        _require(1 <= len(password) <= 4096)
        request = client.build_request(
            "POST",
            LOGIN,
            headers={"Origin": ORIGIN, "X-CSRF-Token": current.csrf},
            json={"password": password},
        )
        del password
        active = _session(client, "login", request)
        del request
        _require(active.authenticated and active.password_required)
        _require(active.cookie != current.cookie and active.csrf != current.csrf)
        current = active
    confirmed = _session(client, "confirm", client.build_request("GET", SESSION))
    _require(confirmed == current and confirmed.authenticated)
    print("session_ready=True", flush=True)
    for step, path, key in READS:
        result = json.loads(_read(client, step, client.build_request("GET", path)))
        rows, total = result["items"], result["total_count"]
        _require(type(total) is int and total >= 0)
        _require(isinstance(rows, list) and len(rows) == min(total, 1))
        if rows:
            UUID(rows[0][key])
        print(f"{step}_count={len(rows)}", flush=True)


def main(*, transport: httpx.MockTransport | None = None) -> int:
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        if len(sys.argv) != 1 or not sys.stdin.isatty() or not sys.stderr.isatty():
            print("tty_ready=False")
            return 2
        with (
            warnings.catch_warnings(),
            httpx.Client(
                base_url=ORIGIN,
                trust_env=False,
                follow_redirects=False,
                timeout=8,
                headers={"Accept-Encoding": "identity"},
                transport=transport,
            ) as client,
        ):
            warnings.simplefilter("error")
            try:
                _check(client)
            finally:
                client.cookies.clear()
    except (Exception, KeyboardInterrupt):
        # HTTP 异常、响应解析错误和终端异常都可能带有敏感文本。
        print("smoke_ok=False")
        return 1
    finally:
        logging.disable(previous)
    print("smoke_ok=True")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


# 下方只由离线测试入口使用。双重隔离，假传输以外的连接也必须失败。
def _fake(case: str) -> tuple[int, list[httpx.Request], str]:
    from io import StringIO
    from unittest.mock import patch

    calls: list[httpx.Request] = []
    terminal = StringIO()
    secret = "fixture-private"
    identifier = "c516cdec-cf73-46fe-8b2f-776b92bfbde8"
    active = case in {"local", "existing"}

    def fake_password(prompt: str, *, stream: StringIO) -> str:
        stream.write(prompt)
        if case == "echo":
            warnings.warn(secret, getpass.GetPassWarning, stacklevel=2)
        if case == "interrupt":
            raise KeyboardInterrupt
        return "" if case == "empty" else secret

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal active
        calls.append(request)
        path = request.url.path
        if path == "/":
            if case == "redirect":
                return httpx.Response(302, headers={"Location": "https://example.invalid/"})
            html = '<title>FinIntel</title><div id="root">FinIntel 本地财经情报研究终端</div>'
            return httpx.Response(
                200,
                text=secret if case == "wrong_page" else html,
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        if path == LOGIN:
            if case == "timeout":
                raise httpx.ReadTimeout(secret)
            if case in {"401", "429", "307"}:
                return httpx.Response(
                    int(case),
                    text=secret,
                    headers={"Location": "https://example.invalid/fixture-private"},
                )
            active = True
        if path in (SESSION, LOGIN):
            logged = active and not (case == "expired" and path == SESSION)
            csrf = "b" * 64 if logged and case != "old_csrf" else "a" * 64
            value = "fixture-after" if logged and case != "old_cookie" else "fixture-before"
            headers = {
                "Cache-Control": "no-store",
                "Set-Cookie": f"finintel_session={value}; HttpOnly; Path=/; SameSite=strict",
            }
            if case == "malformed":
                return httpx.Response(
                    200, headers={**headers, "Content-Type": "application/json"}, text=secret
                )
            if case == "insecure_cookie":
                headers["Set-Cookie"] = "finintel_session=fixture-before; Path=/"
            if case == "no_cookie":
                del headers["Set-Cookie"]
            if case == "cache":
                del headers["Cache-Control"]
            return httpx.Response(
                200,
                headers=headers,
                json={
                    "authenticated": "false" if case == "wrong_type" else logged,
                    "password_required": case != "local",
                    "csrf_token": "" if case == "bad_csrf" else csrf,
                },
            )
        if case == "forbidden":
            return httpx.Response(403, text=secret)
        row = {"id": identifier, "reservation_id": identifier, "title": secret}
        rows = [] if path.endswith("/tasks") else [row]
        if case == "oversized":
            rows = [row, row]
        return httpx.Response(200, json={"items": rows, "total_count": len(rows)})

    argv = ["smoke", secret] if case == "args" else ["smoke"]
    with (
        patch("socket.socket.connect", side_effect=AssertionError("禁止网络")) as connect,
        patch.object(sys, "argv", argv),
        patch.object(sys, "stdout", terminal),
        patch.object(sys, "stderr", terminal),
        patch.object(sys, "stdin", terminal),
        patch.object(terminal, "isatty", return_value=case != "pipe"),
        patch.object(getpass, "getpass", fake_password),
    ):
        code = main(transport=httpx.MockTransport(handle))
        connect.assert_not_called()
    output = terminal.getvalue()
    assert all(
        re.fullmatch(r"(?:[a-z_]+=(?:True|False|[0-9]+) ?)+|FININTEL_PASSWORD_READY", line)
        for line in output.splitlines()
    )
    for private in (
        secret,
        identifier,
        "fixture-before",
        "fixture-after",
        "a" * 64,
        "b" * 64,
        "http:",
        "https:",
        "finintel_session",
        "csrf_token",
    ):
        assert private not in output
    return code, calls, output


def test_login_and_read_only() -> None:
    code, calls, output = _fake("password")
    assert code == 0
    assert output.count("FININTEL_PASSWORD_READY") == 1
    assert "tasks_count=0" in output
    assert "usage_count=1" in output
    assert output.endswith("smoke_ok=True\n")
    assert [(r.method, str(r.url)) for r in calls] == [
        ("GET", ORIGIN + "/"),
        ("GET", ORIGIN + SESSION),
        ("POST", ORIGIN + LOGIN),
        ("GET", ORIGIN + SESSION),
        ("GET", ORIGIN + "/api/v1/live-sessions?limit=1"),
        ("GET", ORIGIN + "/api/v1/tasks?limit=1"),
        ("GET", ORIGIN + "/api/v1/external-services/usage?limit=1"),
    ]
    login = calls[2]
    assert login.headers["origin"] == "http://127.0.0.1:8080"
    assert login.headers["x-csrf-token"] == "a" * 64
    assert login.headers["cookie"] == "finintel_session=fixture-before"
    assert json.loads(login.content) == {"password": "fixture-private"}
    for request in calls[3:]:
        assert request.headers["cookie"] == "finintel_session=fixture-after"
        assert not request.content
        assert "x-csrf-token" not in request.headers


def test_authenticated_session_never_prompts() -> None:
    for case in ("existing", "local"):
        code, calls, output = _fake(case)
        assert code == 0
        assert "FININTEL_PASSWORD_READY" not in output
        assert all(r.method == "GET" for r in calls)


def test_reject_before_password() -> None:
    for case in (
        "args",
        "pipe",
        "wrong_page",
        "redirect",
        "no_cookie",
        "insecure_cookie",
        "bad_csrf",
        "cache",
        "malformed",
        "wrong_type",
    ):
        code, calls, output = _fake(case)
        assert code == (2 if case in ("args", "pipe") else 1), case
        if case in ("args", "pipe"):
            assert not calls
        elif case in ("wrong_page", "redirect"):
            assert len(calls) == 1
        else:
            assert len(calls) == 2
        assert "FININTEL_PASSWORD_READY" not in output
        assert all(r.method == "GET" for r in calls)


def test_no_password_fallback_or_retry() -> None:
    for case in (
        "echo",
        "interrupt",
        "empty",
        "401",
        "429",
        "307",
        "timeout",
        "old_cookie",
        "old_csrf",
        "expired",
        "forbidden",
        "oversized",
    ):
        code, calls, output = _fake(case)
        assert code == 1, case
        assert output.count("FININTEL_PASSWORD_READY") == 1
        assert output.endswith("smoke_ok=False\n")
        assert all(str(r.url).startswith(ORIGIN + "/") for r in calls)
        if case in ("echo", "interrupt", "empty"):
            assert len(calls) == 2
        elif case in ("forbidden", "oversized"):
            assert len(calls) == 5
        elif case == "expired":
            assert len(calls) == 4
        else:
            assert len(calls) == 3
        assert [r.url.path for r in calls if r.method != "GET"] == (
            [LOGIN] if len(calls) > 2 else []
        )
