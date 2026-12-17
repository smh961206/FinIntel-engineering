"""仅在独立无网虚拟显示器上比较窗口、页面、文档与可见元素。"""

import os
import secrets
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from m101_sandbox import check
from playwright.sync_api import CDPSession, Page, Route, sync_playwright

BASE = "https://window-probe.invalid/"
HTML = """<!doctype html><meta charset=utf-8><title>离线测试</title>
<style>
#target, #extra { position:absolute; left:100px; top:100px; width:180px; height:100px }
#extra { background:#234; z-index:2 }
</style>
<img id="target" aria-label="二维码" alt="合成色块"
 src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='180' height='100'%3E
 %3Crect width='180' height='100' fill='green'/%3E%3C/svg%3E">
<details><summary>展开测试层</summary><div id="extra"></div></details>"""


def field(value: bytes) -> bytes:
    return struct.pack(">H", len(value)) + value


def start_display() -> None:
    auth = Path("/tmp/.X11-unix/authority")
    auth.write_bytes(
        struct.pack(">H", 256)
        + field(os.uname().nodename.encode())
        + field(b"73")
        + field(b"MIT-MAGIC-COOKIE-1")
        + field(secrets.token_bytes(16))
    )
    auth.chmod(0o600)
    with subprocess.Popen(
        [
            "Xvfb",
            ":73",
            "-screen",
            "0",
            "1024x768x24",
            "-nolisten",
            "tcp",
            "-auth",
            str(auth),
            "-displayfd",
            "1",
        ],
        stdout=subprocess.PIPE,
    ) as xvfb:
        try:
            assert xvfb.stdout is not None
            assert xvfb.stdout.readline().strip() == b"73"
            Path("/tmp/.X11-unix/ready").touch()
            xvfb.wait(timeout=75)
        finally:
            xvfb.terminate()


@dataclass(frozen=True)
class Identity:
    window: int
    target: str
    frame: str
    document: str
    url: str
    title: str


def observe(session: CDPSession) -> Identity:
    info = session.send("Target.getTargetInfo")["targetInfo"]
    frame = session.send("Page.getFrameTree")["frameTree"]["frame"]
    return Identity(
        session.send("Browser.getWindowForTarget")["windowId"],
        info["targetId"],
        frame["id"],
        frame["loaderId"],
        frame["url"],
        info["title"],
    )


def serve(route: Route) -> None:
    req = route.request
    if (
        req.url not in {BASE + "one", BASE + "two"}
        or req.method != "GET"
        or req.resource_type != "document"
    ):
        route.abort()
        return
    route.fulfill(
        content_type="text/html; charset=utf-8",
        body=HTML,
        headers={
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
            ),
            "Cache-Control": "no-store",
        },
    )


def front_element(page: Page) -> str:
    # 测试断言只读取合成页的元素标识，不保存画面。
    value = page.evaluate("document.elementFromPoint(150, 140).id")
    assert isinstance(value, str)
    return value


def probe() -> None:
    if not __debug__:
        raise RuntimeError("禁止关闭测试断言")
    os.environ.update(DISPLAY=":73", XAUTHORITY="/tmp/.X11-unix/authority")
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chromium", chromium_sandbox=True, headless=False)
        try:
            ctx = browser.new_context(
                offline=True,
                java_script_enabled=False,
                no_viewport=True,
                accept_downloads=False,
                service_workers="block",
            )
            ctx.route("**/*", serve)
            ctx.route_web_socket("**/*", lambda ws: ws.close())
            page = ctx.new_page()
            page.set_default_timeout(5000)
            session = ctx.new_cdp_session(page)
            page.goto(BASE + "one")
            check()
            assert front_element(page) == "target"
            target = page.locator("img[aria-label='二维码']")
            assert target.is_visible()
            assert target.evaluate("img => img.naturalWidth") == 180
            clear = target.screenshot()
            before = observe(session)
            page.locator("summary").click()
            assert front_element(page) == "extra"
            assert target.is_visible()
            covered = target.screenshot()
            assert clear != covered
            assert covered == page.locator("#extra").screenshot()
            assert observe(session) == before
            print("纯色样本：被遮挡时 is_visible 仍返回真，目标截图与遮挡层完全相同")
            assert ctx.pages == [page]
            print("同文档遮挡：前景元素已改变，窗口、标签、主框架、文档、URL、标题均未变")
            page.goto(BASE + "two")
            after = observe(session)
            assert after.window == before.window
            assert after.target == before.target
            assert after.document != before.document
            assert after.url != before.url
            print("跨文档导航：窗口、标签未变，文档和 URL 已变")
            other = ctx.new_page()
            other.goto(BASE + "two")
            other.bring_to_front()
            second = observe(ctx.new_cdp_session(other))
            assert second.target != after.target
            assert second.window == after.window
            assert second.url == after.url
            assert len(ctx.pages) == 2
            print("第二标签：窗口和 URL 未变，标签标识已变")
            ctx.close()
            assert not browser.contexts
        finally:
            browser.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["display"]:
        start_display()
    else:
        probe()
