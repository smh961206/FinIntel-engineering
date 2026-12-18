"""仅供离线 Chromium 测试使用。所有平台响应均由本地合成。"""

from __future__ import annotations

import base64
import struct
import zlib
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from finintel.auth.browser import OfflineRoute


async def resolve_fixture(host: str) -> tuple[str, ...]:
    return ("1.1.1.1",)


def qr_fixture(second: bool = False) -> str:
    """本机生成的 M101-TEST-A/B 二维码矩阵，仅含测试文本。"""
    rows = (
        "3f9efe 20a082 2e9cba 2e94ba 2eaeba 208482 3faafe 800 2a8224 1774f2 3dc4ac "
        "b1f70 28fcac 38d2 3f9a70 208888 2ebafe 2e9504 2ea58a 20975e 3fa5fa"
        if second
        else "3facfe 209a82 2eb2ba 2e9cba 2e92ba 20a082 3faafe 400 28ce4a 3310a6 24b1f8 "
        "f2224 24e1f8 3d86 3fa724 209ddc 2e97aa 2e9850 2eb0de 20820a 3fb0ae"
    )

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    pixels = bytearray()
    for row in ["0"] * 4 + rows.split() + ["0"] * 4:
        line = b"".join(
            (b"\0" if int(row, 16) << 3 & (1 << bit) else b"\xff") * 4 for bit in range(28, -1, -1)
        )
        pixels.extend((b"\0" + line) * 4)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 116, 116, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(pixels)))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode()


QR_HTML = """<!doctype html><meta charset="utf-8"><script>
async function refresh() {
    const response = await fetch('/passport/web/get_qrcode/');
    const {data} = await response.json();
    const img = new Image();
    img.src = 'data:image/png;base64,' + data.qrcode;
    await img.decode();
    img.setAttribute('aria-label', '二维码');
    document.body.replaceChildren(img);
}
addEventListener("DOMContentLoaded", refresh);
</script><body></body>"""


class Fixture:
    expired = False
    broken = False

    def __init__(self, *, simulate_scan: bool = False) -> None:
        self.simulate_scan = simulate_scan
        self.paths: list[str] = []

    async def intercept(self, route: OfflineRoute) -> None:
        url = urlsplit(route.url)
        assert route.target.host == url.hostname
        assert route.target.address == "1.1.1.1"
        path = url.path
        self.paths.append(path)
        cookie = await route.cookie() or ""

        async def html(body: str) -> None:
            await route.fulfill(content_type="text/html; charset=utf-8", body=body)

        if path == "/passport/web/get_qrcode/":
            await route.fulfill(json={"message": "success", "data": {"qrcode": qr_fixture()}})
        elif path == "/login" or (path == "/" and "sessionid=" not in cookie):
            confirmation = ""
            if self.simulate_scan:
                name, domain = (
                    ("SESSDATA", "bilibili.com")
                    if path == "/login"
                    else ("sessionid", "douyin.com")
                )
                confirmation = (
                    "<script>setTimeout(() => {document.cookie='"
                    f"{name}=fixture; Domain=.{domain}; Path=/; Secure"
                    "'}, 4000)</script>"
                )
            if path == "/":
                await html(QR_HTML + confirmation)
                return
            await html(
                """<!doctype html><meta charset="utf-8"><div class="login-scan-box">
                <canvas width="100" height="100"></canvas>
                <img aria-label="二维码" style="display:block;width:120px;height:120px"
                    src="data:image/gif;base64,R0lGODlhAQABAAD/ACwAAAAAAQABAAACADs="/></div>
                <img src="https://denied.invalid/outside">"""
                + confirmation
            )
        elif path == "/x/web-interface/nav":
            assert "SESSDATA=fixture" in cookie
            await route.fulfill(
                json={"code": -101}
                if self.expired
                else {
                    "code": 0,
                    "data": {"isLogin": True, "mid": 91, "uname": "小天明"},
                }
            )
        elif path == "/":
            await html("<script>fetch('/aweme/v1/web/user/profile/self/')</script>")
        elif path.startswith("/user/"):
            await html("<script>fetch('/aweme/v1/web/user/profile/other/')</script>")
        elif path.startswith("/aweme/"):
            await route.fulfill(
                json={
                    "status_code": 0,
                    "user": {
                        "uid": "88",
                        "sec_uid": "test-user",
                        "unique_id": "sea.77",
                        "nickname": "小天明",
                        "avatar_thumb": {
                            "url_list": [
                                "https://invalid.example",
                                "https://p3.douyinpic.com/aweme/100x100/exampleavatar.jpg",
                            ]
                        },
                    },
                }
                if not self.broken
                else {"status_code": 0}
            )
        elif path == "/91":
            await html("<script>fetch('https://api.bilibili.com/x/space/wbi/acc/info')</script>")
        elif path == "/x/space/wbi/acc/info":
            await route.fulfill(
                cors=True,
                json={
                    "code": 0,
                    "data": {
                        "mid": 91,
                        "name": "海风财经",
                        "face": "http://i0.hdslb.com/bfs/face/" + "a" * 40 + ".jpg",
                        "live_room": {"roomid": 123},
                    },
                },
            )
        elif path == "/room/v1/Room/get_info":
            assert urlsplit(route.url).query == "room_id=123"
            await route.fulfill(
                json={"code": 0, "data": {"uid": 91, "room_id": 123, "live_status": 0}}
            )
        elif path.endswith("check_user_live_status/"):
            await route.fulfill(
                json={
                    "status_code": 0,
                    "data": [
                        {"user_live": [{"user_id": "88", "live_status": 1, "room_id": "111"}]}
                    ],
                }
            )
        elif path.endswith("reflow/info/"):
            assert "sec_user_id=test-user" in url.query
            await route.fulfill(
                json={
                    "status_code": 0,
                    "data": {
                        "room": {
                            "id": 111,
                            "status": 2,
                            "owner": {"sec_uid": "test-user", "web_rid": "222"},
                        }
                    },
                }
            )
        else:
            await route.abort()
