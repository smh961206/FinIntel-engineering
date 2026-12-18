"""沙箱 Chrome 离线验证抖音页面响应过滤。无账号，无网络。"""

import asyncio
from unittest.mock import patch

from playwright.async_api import Route, async_playwright

from finintel.auth.douyin_session import ENTER, DouyinSession


async def verify() -> None:
    room = "https://live.douyin.com/123"
    calls: list[str] = []

    async def fixture(route: Route) -> None:
        url = route.request.url
        calls.append(url)
        if url == room:
            await route.fulfill(
                content_type="text/html",
                body="""<script>
                (async () => {
                    await fetch('/live/test.flv').catch(()=>{});
                    await fetch('/webcast/room/web/enter/?web_rid=456');
                    await new Promise(resolve=>setTimeout(resolve,450));
                    await fetch('/webcast/room/web/enter/?web_rid=123');
                })()
            </script>""",
            )
        else:
            await route.fulfill(json={"room": url[-3:]})

    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            ctx = await browser.new_context(offline=True, service_workers="block")
            session = DouyinSession(browser, None)
            with patch.object(Route, "continue_", fixture):
                result = await session._visit(ctx, room, ENTER, allow_home=False)
            assert result == {"room": "123"}
            assert all(".flv" not in url for url in calls)
            assert not ctx.pages
            print("PASS: 仅接收匹配直播间的响应，阻止播放器拉流，页面已关闭")
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(verify())
