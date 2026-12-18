"""断网 Chrome 验证官方直播页响应筛选，不加载真实凭据或平台页面。"""

import asyncio

import pytest
from playwright.async_api import Browser, Route, async_playwright

from finintel.auth.douyin_session import ENTER, DouyinSession
from finintel.auth.poll_errors import EnterUnavailable, Limited

ROOM = "https://live.douyin.com/123"
BOOT = "https://live.douyin.com/static/player.json"


async def check(browser: Browser, case: str) -> None:
    context = await browser.new_context(offline=True, service_workers="block")
    calls: list[str] = []
    rid = "456" if case == "other" else "123"
    target = ENTER + "?web_rid=" + rid
    delay = 15500 if case == "slow" else 0
    page = f"""<!doctype html><script>
    fetch('/live.flv?x=1').catch(()=>{{}});
    fetch('/write',{{method:'POST'}}).catch(()=>{{}});
    fetch('/static/player.json').then(r=>r.json()).then(()=>{{
        setTimeout(()=>fetch('{target}'),{delay})
    }});
    </script>"""

    if case == "silent":
        page = page.replace(f"fetch('{target}')", "null")

    async def serve(route: Route) -> None:
        req = route.request
        calls.append(req.url)
        if req.method != "GET":
            await route.abort()
        elif req.url == ROOM:
            await route.fulfill(content_type="text/html", body=page)
        elif req.url == BOOT:
            await route.fulfill(json={"ready": True})
        elif req.url == target and case == "lost":
            await route.abort()
        elif req.url == target and case == "invalid":
            await route.fulfill(content_type="application/json", body="invalid")
        elif req.url == target:
            await route.fulfill(
                status={"denied": 403, "busy": 503, "limited": 429}.get(case, 200),
                json={"status_code": 0, "case": case},
            )
        else:
            await route.abort()

    await context.route("**/*", serve)
    try:
        reader = DouyinSession(browser, None)
        visit = reader._visit(context, ROOM, ENTER, allow_home=True)
        if case == "slow":
            data = await visit
            assert data
            assert data["case"] == case
        elif case == "limited":
            with pytest.raises(Limited):
                await visit
        else:
            with pytest.raises(EnterUnavailable) as exc:
                await visit
            assert (
                exc.value.reason
                == {
                    "silent": "ENTER_NOT_SENT",
                    "lost": "ENTER_NO_RESPONSE",
                    "invalid": "ENTER_INVALID",
                    "other": "ENTER_MISMATCH",
                    "denied": "ENTER_REJECTED",
                    "busy": "ENTER_SERVER_ERROR",
                }[case]
            )
        assert calls == ([ROOM, BOOT] if case == "silent" else [ROOM, BOOT, target]), (
            case,
            len(calls),
        )
        assert not context.pages
        print("PASS", case, flush=True)
    finally:
        await context.close()


async def main() -> None:
    async with async_playwright() as engine:
        browser = await engine.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            async with asyncio.TaskGroup() as group:
                for case in (
                    "slow",
                    "other",
                    "denied",
                    "busy",
                    "limited",
                    "silent",
                    "lost",
                    "invalid",
                ):
                    group.create_task(check(browser, case))
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
