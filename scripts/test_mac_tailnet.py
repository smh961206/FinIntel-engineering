"""在临时容器内用同进程假后端验证入口，不加入业务网络。"""

import os
import subprocess
import time
from collections.abc import Iterator
from http.client import HTTPConnection

import pytest

from deploy.tailnet.mac import render

HOST = "test.example.ts.net"
USER = "owner@example.com"
HEADERS = {"Host": HOST, "Tailscale-User-Login": USER, "X-Forwarded-Proto": "https"}
FAKE = """
    server {
        listen 127.0.0.1:8082;
        add_header Set-Cookie "finintel_session=dummy; Path=/; SameSite=Lax";
        add_header X-Origin $http_origin;
        add_header X-Host $http_host;
        add_header X-Csrf $http_x_csrf_token;
        add_header X-Leak "$http_x_forwarded_proto$http_tailscale_user_login$http_forwarded$http_x_real_ip$http_x_forwarded_host$http_x_forwarded_for";
        add_header X-Bytes $http_range;
        location / { return 200 "$request_uri"; }
    }
}
"""


def docker(*args: str) -> str:
    return subprocess.check_output(["docker", *args], text=True, timeout=20).strip()


@pytest.fixture(scope="module")
def port() -> Iterator[int]:
    config = render(HOST, USER).replace("finintel-demo-web-1:8080", "127.0.0.1:8082")
    config = config.rstrip().removesuffix("}") + FAKE
    container = docker(
        "run",
        "-d",
        "--pull=never",
        "--read-only",
        "--cap-drop=ALL",
        "--user",
        "101:101",
        "--tmpfs",
        "/tmp:size=16m,mode=1777",
        "-p",
        "127.0.0.1::8081",
        "--entrypoint",
        "/bin/sh",
        "-e",
        "GATEWAY_CONF=" + config,
        os.environ["TEST_WEB_IMAGE"],
        "-ec",
        'printf "%s" "$GATEWAY_CONF" > /tmp/nginx.conf && exec nginx -c /tmp/nginx.conf -g "daemon off;"',
    )
    try:
        number = int(docker("port", container, "8081/tcp").split(":")[-1])
        for _ in range(30):
            try:
                request(number)
                break
            except OSError:
                time.sleep(0.1)
        yield number
    finally:
        docker("stop", "-t", "2", container)
        docker("rm", container)


def request(
    port: int, method: str = "GET", **headers: str
) -> tuple[int, dict[str, str], bytes]:
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request(method, "/api/v1/session?test=1", headers=HEADERS | headers)
        result = connection.getresponse()
        return result.status, dict(result.getheaders()), result.read()
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Host": "invalid.example"}, 421),
        ({"Tailscale-User-Login": ""}, 403),
        ({"Tailscale-User-Login": "another@example.com"}, 403),
        ({"Tailscale-Funnel-Request": "?1"}, 403),
        ({"X-Forwarded-Proto": "http"}, 403),
        ({"Origin": "https://elsewhere.example"}, 403),
    ],
)
def test_denied(port: int, headers: dict[str, str], expected: int) -> None:
    assert request(port, **headers)[0] == expected


@pytest.mark.parametrize(
    "origin", ["", "null", "http://127.0.0.1:8080", "https://" + HOST + ".evil"]
)
def test_write_requires_origin(port: int, origin: str) -> None:
    assert request(port, "POST", Origin=origin)[0] == 403


def test_same_origin(port: int) -> None:
    status, headers, body = request(
        port,
        "POST",
        Origin="https://" + HOST,
        **{
            "X-CSRF-Token": "fake",
            "Forwarded": "fake",
            "X-Forwarded-For": "fake",
            "X-Forwarded-Host": "fake",
            "X-Real-IP": "fake",
        },
    )
    assert status == 200 and body == b"/api/v1/session?test=1"
    assert headers["X-Origin"] == "http://127.0.0.1:8080"
    assert headers["X-Host"] == "127.0.0.1:8080" and headers["X-Csrf"] == "fake"
    assert "X-Leak" not in headers
    assert {"secure", "httponly", "samesite=strict"} <= set(
        headers["Set-Cookie"].lower().split("; ")
    )


def test_range(port: int) -> None:
    status, headers, _ = request(port, Range="bytes=0-99")
    assert status == 200 and headers["X-Bytes"] == "bytes=0-99"
    assert "X-Origin" not in headers


def test_template_inputs() -> None:
    with pytest.raises(SystemExit):
        render("*.example.ts.net", USER)
    with pytest.raises(SystemExit):
        render(HOST, 'a";return 200;')
