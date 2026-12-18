"""按本人请求临时留存一次扫码流程的脱敏 Chromium 视口。默认关闭。"""

import asyncio
import os
import re
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from playwright.async_api import Error, Frame, Page

ROOT = Path("/tmp/finintel-verify-trace")
TIMES = (0, 0.6, 1.5, 3, 7, 15)
Moment = Literal["opened", "released", "closed", "home", "requested", "stopped"]
MOMENTS: tuple[Moment, ...] = ("opened", "released", "closed", "home", "requested", "stopped")
_cleanup: set[asyncio.Task[None]] = set()


def claim(failure_only: bool = False) -> bool:
    marker = ROOT / ("failure" if failure_only else "armed")
    try:
        info = ROOT.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or not 0 <= time.time() - marker.lstat().st_mtime <= 900
        ):
            return False
        marker.unlink()
        return True
    except OSError:
        return False


def save(index: int, image: bytes) -> None:
    path = ROOT / f"{index:02}.png"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(image)


async def expire() -> None:
    await asyncio.sleep(900)
    for index in range(len(TIMES)):
        await asyncio.to_thread((ROOT / f"{index:02}.png").unlink, missing_ok=True)


class VerificationTrace:
    def __init__(self) -> None:
        self.start = 0.0
        self.index = 0
        self.taken: set[Moment] = set()

    async def arm(self, *, failure_only: bool = False) -> None:
        if not self.start and await asyncio.to_thread(claim, failure_only):
            self.start = time.monotonic()
            task = asyncio.create_task(expire())
            _cleanup.add(task)
            task.add_done_callback(_cleanup.discard)

    async def moment(
        self, page: Page, origin: str, stage: Moment, trusted: Callable[[Frame], bool]
    ) -> None:
        """只截原生扫码的实际视口。旧验证框消失后绝不沿用旧坐标。"""
        if not self.start or stage in self.taken or time.monotonic() - self.start >= 900:
            return
        url, frames = page.url, page.frames

        async def eligible() -> bool:
            return (
                url.startswith(origin)
                and page.url == url
                and page.frames == frames
                and page.context.pages == [page]
                and not any(
                    c["name"] == "sessionid" and c["value"]
                    for c in await page.context.cookies([origin])
                )
            )

        try:
            async with asyncio.timeout(2):
                if not await eligible():
                    return
                allowed = [f for f in frames if trusted(f)]
                masks = [f.get_by_text(re.compile(r"^\s*[A-Fa-f0-9]{18,}\s*$")) for f in allowed]
                # 非验证子页只保留占位；验证页必须前后仍是同份官方文档。
                for frame in frames:
                    if frame not in allowed:
                        owner = await frame.frame_element()
                        try:
                            if await owner.is_visible():
                                masks.append(page.locator("iframe,frame"))
                                break
                        finally:
                            await owner.dispose()
                image = await page.screenshot(
                    timeout=1200,
                    scale="css",
                    mask=masks,
                    mask_color="#e2e8f0",
                    style="""input, textarea, [contenteditable], video, object, embed,
                    [class*="avatar" i], [class*="nickname" i], [class*="account" i],
                    [class*="qrcode" i], [class*="qr-code" i], [id*="qrcode" i],
                    [aria-label*="二维码"], [alt*="二维码"], [aria-label*="扫码登录"],
                    img[src^="data:image/png;base64,"], canvas:not([id*="captcha" i]),
                    [class*="captcha_id" i], [class*="captcha-id" i]
                    {visibility:hidden!important}""",
                )
                if (
                    len(image) <= 2 * 1024 * 1024
                    and await eligible()
                    and all(trusted(f) for f in allowed)
                ):
                    await asyncio.to_thread(save, MOMENTS.index(stage), image)
                    self.taken.add(stage)
        except (Error, OSError):
            return

    async def capture(self, page: Page, origin: str, *, final: bool = False) -> None:
        if not self.start or self.index >= len(TIMES):
            return
        if not final and time.monotonic() - self.start < TIMES[self.index]:
            return

        async def eligible() -> bool:
            return (
                page.url == origin
                and page.frames == [page.main_frame]
                and page.context.pages == [page]
                and not any(
                    c["name"] == "sessionid" and c["value"]
                    for c in await page.context.cookies([origin])
                )
            )

        try:
            if not await eligible():
                self.index = len(TIMES)
                return
            image = await page.screenshot(
                timeout=1200,
                scale="css",
                style="""img, svg, canvas, video, iframe, input, textarea, [contenteditable],
                [class*="qrcode" i], [id*="captcha" i], [aria-label*="二维码"]
                {visibility:hidden!important}
                *,*::before,*::after {background-image:none!important}""",
            )
            if await eligible() and len(image) <= 2 * 1024 * 1024:
                await asyncio.to_thread(save, self.index, image)
            self.index = len(TIMES) if final else self.index + 1
        except (Error, OSError):
            # 诊断失败不可改变扫码结果。
            self.index = len(TIMES)
