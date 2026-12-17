#!/usr/bin/env python3
"""HTTP security and session checks against the actual Compose gateway."""

from __future__ import annotations

import argparse
import json
from http.cookiejar import Cookie
from pathlib import Path
from typing import Any

import httpx


def _headers(origin: str, *, csrf: str | None = None) -> dict[str, str]:
    headers = {"Origin": origin}
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    return headers


def _save_cookie_jar(client: httpx.Client, path: Path) -> None:
    values = [
        {
            "name": cookie.name,
            "value": cookie.value,
            "domain": cookie.domain,
            "path": cookie.path,
            "secure": cookie.secure,
        }
        for cookie in client.cookies.jar
    ]
    path.write_text(json.dumps(values), encoding="utf-8")
    path.chmod(0o600)


def _load_cookie_jar(path: Path) -> httpx.Cookies:
    cookies = httpx.Cookies()
    for item in json.loads(path.read_text(encoding="utf-8")):
        cookie: Cookie = Cookie(
            version=0,
            name=str(item["name"]),
            value=str(item["value"]),
            port=None,
            port_specified=False,
            domain=str(item["domain"]),
            domain_specified=bool(item["domain"]),
            domain_initial_dot=str(item["domain"]).startswith("."),
            path=str(item["path"]),
            path_specified=True,
            secure=bool(item["secure"]),
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={"HttpOnly": ""},
            rfc2109=False,
        )
        cookies.jar.set_cookie(cookie)
    return cookies


def _session_cookie(client: httpx.Client) -> str:
    value = client.cookies.get("finintel_session")
    if value is None:
        raise RuntimeError("session cookie missing")
    return value


def local_checks(base_url: str, origin: str) -> dict[str, Any]:
    with httpx.Client(
        base_url=base_url,
        follow_redirects=False,
        timeout=10,
        trust_env=False,
    ) as client:
        web_health = client.get("/healthz")
        assert web_health.status_code == 200, (
            web_health.status_code,
            web_health.text,
        )
        assert "content-security-policy" in web_health.headers

        health = client.get("/api/v1/health")
        assert health.status_code == 200
        health_payload = health.json()
        assert health_payload["status"] == "ok"
        components = {
            item["name"]: item["status"] for item in health_payload["components"]
        }
        assert components["schema"] == "ok:m101_0001"
        assert components["table_count"] == "ok"
        assert components["business_runtime"] == "ready:fake"
        assert components["runtime"] == "mode:fake,capture:off,paid:off,remote:off"
        assert health.headers["cache-control"] == "no-store"

        session = client.get("/api/v1/session")
        assert session.status_code == 200
        payload = session.json()
        assert payload["authenticated"] is True
        assert payload["password_required"] is False
        set_cookie = session.headers["set-cookie"].lower()
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie
        assert "secure" not in set_cookie

        invalid_host = client.get(
            "/api/v1/session",
            headers={"Host": "evil.example", "X-Forwarded-Host": "localhost"},
        )
        assert invalid_host.status_code == 421, (
            invalid_host.status_code,
            invalid_host.text,
        )

        spoofed_proxy = client.get(
            "/api/v1/session",
            headers={"X-Forwarded-For": "127.0.0.1"},
        )
        assert spoofed_proxy.status_code == 400, (
            spoofed_proxy.status_code,
            spoofed_proxy.text,
        )
        assert spoofed_proxy.json()["code"] == "PROXY_HEADERS_FORBIDDEN"

        cross_origin = client.post(
            "/api/v1/session/logout",
            headers={
                **_headers("https://evil.example", csrf=payload["csrf_token"]),
                "Idempotency-Key": "logout-cross-origin",
            },
        )
        assert cross_origin.status_code == 403, (
            cross_origin.status_code,
            cross_origin.text,
        )

        missing_csrf = client.post(
            "/api/v1/session/logout",
            headers={
                "Origin": origin,
                "Idempotency-Key": "logout-missing-csrf",
            },
        )
        assert missing_csrf.status_code == 422

        logout = client.post(
            "/api/v1/session/logout",
            headers={
                **_headers(origin, csrf=payload["csrf_token"]),
                "Idempotency-Key": "logout-valid",
            },
        )
        assert logout.status_code == 200
        assert logout.json() == {"ok": True}
        return {
            "health": health_payload,
            "host_rejection": invalid_host.status_code,
            "proxy_header_rejection": spoofed_proxy.status_code,
            "cross_origin_rejection": cross_origin.status_code,
            "missing_csrf_rejection": missing_csrf.status_code,
            "local_session": "pass",
            "logout": "pass",
        }


def password_login(
    base_url: str,
    origin: str,
    password: str,
    cookie_file: Path,
) -> dict[str, Any]:
    with httpx.Client(
        base_url=base_url,
        follow_redirects=False,
        timeout=10,
        trust_env=False,
    ) as client:
        preauth_response = client.get("/api/v1/session")
        preauth = preauth_response.json()
        assert preauth["authenticated"] is False
        assert preauth["password_required"] is True
        old_cookie = _session_cookie(client)

        wrong = client.post(
            "/api/v1/session/login",
            headers=_headers(origin, csrf=preauth["csrf_token"]),
            json={"password": "wrong-password"},
        )
        assert wrong.status_code == 401, (wrong.status_code, wrong.text)

        login = client.post(
            "/api/v1/session/login",
            headers=_headers(origin, csrf=preauth["csrf_token"]),
            json={"password": password},
        )
        assert login.status_code == 200, (login.status_code, login.text)
        assert login.json()["authenticated"] is True
        assert _session_cookie(client) != old_cookie
        _save_cookie_jar(client, cookie_file)
        return {"password_login": "pass", "wrong_password_rejection": 401}


def expired_checks(
    base_url: str,
    origin: str,
    cookie_file: Path,
) -> dict[str, Any]:
    with httpx.Client(
        base_url=base_url,
        cookies=_load_cookie_jar(cookie_file),
        follow_redirects=False,
        timeout=10,
        trust_env=False,
    ) as client:
        expired = client.get("/api/v1/session")
        assert expired.status_code == 200
        payload = expired.json()
        assert payload["authenticated"] is False
        logout = client.post(
            "/api/v1/session/logout",
            headers={
                **_headers(origin, csrf=payload["csrf_token"]),
                "Idempotency-Key": "logout-expired",
            },
        )
        assert logout.status_code == 200
        return {"idle_expiry": "pass", "post_expiry_logout": "pass"}


def rate_limit(base_url: str, origin: str) -> dict[str, Any]:
    with httpx.Client(
        base_url=base_url,
        follow_redirects=False,
        timeout=10,
        trust_env=False,
    ) as client:
        preauth = client.get("/api/v1/session").json()
        statuses: list[int] = []
        for _ in range(5):
            response = client.post(
                "/api/v1/session/login",
                headers=_headers(origin, csrf=preauth["csrf_token"]),
                json={"password": "wrong-password"},
            )
            statuses.append(response.status_code)
        assert statuses[-1] == 429
        assert int(response.headers["retry-after"]) >= 1
        return {"login_rate_limit": "pass", "statuses": statuses}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode", choices=("local", "password-login", "expired", "rate-limit")
    )
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--password-file", type=Path)
    parser.add_argument("--cookie-file", type=Path)
    args = parser.parse_args()
    if args.mode == "local":
        result = local_checks(args.base_url, args.origin)
    elif args.mode == "password-login":
        if args.password_file is None or args.cookie_file is None:
            raise SystemExit(
                "password-login requires --password-file and --cookie-file"
            )
        result = password_login(
            args.base_url,
            args.origin,
            args.password_file.read_text(encoding="utf-8").strip(),
            args.cookie_file,
        )
    elif args.mode == "expired":
        if args.cookie_file is None:
            raise SystemExit("expired requires --cookie-file")
        result = expired_checks(args.base_url, args.origin, args.cookie_file)
    else:
        result = rate_limit(args.base_url, args.origin)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
