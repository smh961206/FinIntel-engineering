"""仅从 API 容器内探测本机 HTTP 和套接字权限，不输出会话、令牌或图像。"""

import json
import os
import stat
import sys
import time
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from pathlib import Path
from uuid import UUID

from finintel.auth.channel import SOCKET

STATE = Path("/tmp/m101-scan-id")


def check(phase: str) -> None:
    assert os.getuid() == 10001
    assert not Path("/run/secrets/platform_key").exists()
    assert not Path("/run/secrets/db_collector").exists()
    assert os.statvfs(SOCKET.parent).f_flag & os.ST_RDONLY
    assert stat.S_IMODE(SOCKET.parent.stat().st_mode) == 0o700
    headers = {"Host": "localhost:8080", "Origin": "http://localhost:8080"}

    def request(path: str, code: int | None = 200, body: bytes | None = None) -> bytes:
        client = HTTPConnection("127.0.0.1", 8000, timeout=8)
        try:
            client.request("POST" if body else "GET", "/api/v1/" + path, body, headers)
            response = client.getresponse()
            assert response.status in ((200, 404) if code is None else (code,)), (
                phase,
                path.split("/")[0],
                response.status,
                code,
            )
            if path == "session":
                jar = SimpleCookie()
                jar.load(response.getheader("Set-Cookie") or "")
                headers["Cookie"] = jar["finintel_session"].OutputString(attrs=[])
            if path.endswith("/qr") and response.status == 200:
                assert response.getheader("Cache-Control") == "no-store"
            return response.read()
        finally:
            client.close()

    components = json.loads(request("health"))["components"]
    assert any(x["name"] == "runtime" and x["status"].startswith("mode:auth,") for x in components)
    headers["X-CSRF-Token"] = json.loads(request("session"))["csrf_token"]
    headers["Content-Type"] = "application/json"
    crash = phase in {"before-crash", "after-crash"}
    headers["Idempotency-Key"] = "offline-crash-scan" if crash else "offline-compose-scan"
    request("fake/credentials", 404)
    if phase == "stopped":
        assert not SOCKET.exists()
        request("credentials", 503)
        print("通过：通道已清理，凭据查询返回 503，模拟路由不可用")
        return
    assert SOCKET.is_socket()
    assert stat.S_IMODE(SOCKET.stat().st_mode) == 0o600
    assert SOCKET.stat().st_uid == os.getuid()
    items = json.loads(request("credentials"))["items"]
    assert {item["platform"] for item in items} == {"douyin", "bilibili"}
    assert all(item["state"] == "missing" for item in items)
    result = json.loads(request("auth-sessions", body=b'{"platform":"bilibili"}'))
    scan = str(UUID(result["id"]))
    path = "auth-sessions/" + scan
    if phase in {"start", "before-crash"}:
        assert result["state"] == "pending"
        STATE.write_text(scan)
        for _ in range(60):
            if request(path + "/qr", code=None).startswith(b"\x89PNG\r\n\x1a\n"):
                break
            time.sleep(0.2)
        else:
            raise AssertionError("未取得合成预览")
        print("通过：授权模式、私有卷、无凭证状态、合成扫码预览")
    else:
        assert phase in {"restarted", "after-crash"}
        assert scan == STATE.read_text()
        expected = "expired" if crash else "cancelled"
        assert json.loads(request(path))["state"] == expected
        request(path + "/qr", 404)
        print(f"通过：原键回执一致，重启后会话为 {expected} 且旧图片失效")


if __name__ == "__main__":
    check(sys.argv[1])
