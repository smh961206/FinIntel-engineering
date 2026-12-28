"""仅在隔离 Compose 项目的网页测试容器内操作合成博主。"""

import asyncio
import os
import re
import sys
from pathlib import Path

from playwright.async_api import Page, async_playwright, expect

ORIGIN = "http://127.0.0.1:8080"
NAME = "离线联测博主"
PROFILES = {
    "bilibili": ("https://space.bilibili.com/91", "123"),
    "douyin": ("https://www.douyin.com/user/test-user", "222"),
}


async def authorize(page: Page, platform: str, *, reuse: bool) -> None:
    await page.get_by_test_id("platform-auth-trigger").click()
    panel = page.get_by_test_id("platform-credential-" + platform)
    if reuse:
        await panel.get_by_role("button", name="检查连接").click()
        await expect(panel.get_by_text("连接已确认")).to_be_visible(timeout=15000)
        await expect(panel.get_by_role("img")).to_have_count(0)
    else:
        await panel.get_by_role("button", name="扫码授权").click()
        await expect(panel.get_by_alt_text("平台授权二维码")).to_be_visible()
        await expect(panel.get_by_text("授权已确认")).to_be_visible(timeout=16000)
    await page.keyboard.press("Escape")
    await expect(panel).to_be_hidden()


async def verify_accounts(page: Page) -> None:
    await expect(page.locator("article")).to_have_count(2)
    for _, address in PROFILES.values():
        card = page.locator("article").filter(has=page.get_by_text(address, exact=True))
        await expect(card).to_be_visible()
        await expect(card.get_by_text("已绑定", exact=True)).to_be_visible()
        await expect(card.locator("time")).to_have_count(0)
        await expect(card.get_by_text("开播状态")).to_have_count(0)
        await expect(card.get_by_role("checkbox")).to_be_checked()
        await expect(card.get_by_role("button", name="关闭直播监控")).to_have_count(
            1
        )
    await expect(page.get_by_label("博主主页地址")).to_have_count(0)


async def revoke_and_restore(page: Page) -> None:
    await page.get_by_test_id("platform-auth-trigger").click()
    panel = page.get_by_test_id("platform-credential-douyin")
    await panel.get_by_role("button", name="撤销", exact=True).click()
    await panel.get_by_role("button", name="确认撤销本地授权").click()
    await expect(panel.get_by_text("已撤销本地授权")).to_be_visible()
    await panel.get_by_role("button", name="扫码授权").click()
    await expect(panel.get_by_alt_text("平台授权二维码")).to_be_visible()
    await panel.get_by_role("button", name="取消扫码").click()
    await expect(panel.get_by_text("已取消", exact=True)).to_be_visible()
    await expect(panel.get_by_alt_text("平台授权二维码")).to_have_count(0)
    await page.keyboard.press("Escape")
    await page.reload()
    await verify_accounts(page)
    await authorize(page, "bilibili", reuse=True)
    await authorize(page, "douyin", reuse=False)
    await page.reload()
    await authorize(page, "douyin", reuse=True)
    await verify_accounts(page)
    print("通过：单独撤销抖音、取消扫码、B站继续复用、抖音重新授权，绑定和监控配置保留", flush=True)


async def exercise(page: Page, *, phase: str) -> None:
    reuse = phase != "bind"
    page.set_default_timeout(15000)
    await page.goto(ORIGIN + "/creators")
    if not reuse:
        await page.get_by_role("button", name="添加博主").click()
        await page.get_by_role("button", name="只建档案").click()
        await page.get_by_role("textbox", name="博主名称").fill(NAME)
        await page.get_by_role("button", name="创建档案").click()
    else:
        await page.get_by_role("link", name=re.compile(NAME)).click()
    await expect(page.get_by_role("heading", name=NAME)).to_be_visible()
    if reuse:
        await verify_accounts(page)
    if phase == "rollback":
        await expect(page.get_by_test_id("platform-auth-trigger")).to_contain_text("模拟")
        await expect(page.get_by_role("button", name="重新解析直播间")).to_have_count(0)
        response = await page.request.get(ORIGIN + "/api/v1/credentials")
        assert response.status == 404, response.status
        print("通过：回退后模拟标识可见、正式凭据路由关闭、双平台绑定及监控保留", flush=True)
        return
    for platform, (profile, address) in PROFILES.items():
        field = page.get_by_label("博主主页地址")
        submit = page.get_by_role("button", name="核验并绑定")
        if not reuse:
            selector = page.get_by_role("combobox", name="平台")
            if await selector.count():
                await selector.select_option(platform)
            await field.fill(profile)
            await expect(submit).to_be_disabled()
        await authorize(page, platform, reuse=reuse)
        card = page.locator("article").filter(has=page.get_by_text(address, exact=True))
        if reuse:
            async with page.expect_response(
                lambda r: r.url.endswith("/room-binding/refresh")
            ) as event:
                await card.get_by_role("button", name="重新解析直播间").click()
            assert (await event.value).status == 200
        else:
            await submit.click()
        await expect(card.get_by_text("已绑定", exact=True)).to_be_visible(timeout=15000)
        if not reuse:
            await card.get_by_role("button", name="开启直播监控").click()
            await expect(card.get_by_role("button", name="关闭直播监控")).to_be_visible()
        print(
            f"通过：{platform} "
            + ("重启后复用授权、刷新直播间" if reuse else "合成授权、主页核验、直播监控开启"),
            flush=True,
        )
    await page.reload()
    await verify_accounts(page)
    print("通过：两条账号记录、双平台直播监控、作品监控及直播间绑定回读", flush=True)


async def main() -> None:
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(channel="chromium", chromium_sandbox=True)
        try:
            page = await browser.new_page(service_workers="block", accept_downloads=False)
            unexpected: list[int] = []
            page.on(
                "response",
                lambda r: (
                    unexpected.append(r.status)
                    if r.status >= 400 and not (r.url.endswith("/qr") and r.status == 404)
                    else None
                ),
            )
            await exercise(page, phase=sys.argv[1])
            if sys.argv[1] == "reuse":
                await revoke_and_restore(page)
            assert not unexpected, unexpected
        finally:
            await browser.close()


if __name__ == "__main__":
    if (
        os.getuid() != 10001
        or os.environ.get("M101_ISOLATED_WEB") != "1"
        or Path("/run/secrets").exists()
        or sys.argv[1:] not in (["bind"], ["reuse"], ["rollback"], ["restored"])
    ):
        raise SystemExit("仅允许隔离的无密钥测试容器")
    asyncio.run(main())
