"""仅由 test_m101_db.sh 在本次临时 PG17 中运行，使用已构建的前端。"""

import asyncio
import base64
import json
import os
import re
import secrets
import socket
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from playwright.async_api import async_playwright, expect

from finintel.app_runtime import RuntimeContext
from finintel.config.models import Role
from finintel.main import create_app

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "apps/web/dist"


def configure(root: Path, origin: str) -> None:
    for name in list(os.environ):
        if name.startswith("FININTEL_"):
            del os.environ[name]
    password = root / "app"
    password.write_text(os.environ["POSTGRES_PASSWORD"] + "-app")
    password.chmod(0o400)
    for key in ("session", "provider"):
        path = root / key
        value = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
        path.write_text(
            json.dumps({"active_key_id": "v1", "keys": [{"key_id": "v1", "key": value}]})
        )
        path.chmod(0o400)
    for key, value in {
        "CONFIG_DIR": str(ROOT / "config"),
        "DB_HOST": "127.0.0.1",
        "DB_PORT": os.environ["M101_TEST_PORT"],
        "DB_NAME": "finintel",
        "DB_USER": "finintel_app",
        "DB_PASSWORD_FILE": str(password),
        "SESSION_KEY_FILE": str(root / "session"),
        "PROVIDER_KEY_FILE": str(root / "provider"),
        "PUBLIC_ORIGIN": origin,
        "ALLOWED_ORIGINS": origin,
    }.items():
        os.environ["FININTEL_" + key] = value


async def check() -> None:
    with TemporaryDirectory() as folder, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        configure(Path(folder), origin)
        runtime = await RuntimeContext.build(Role.API)
        app = create_app(runtime=runtime)
        app.mount("/assets", StaticFiles(directory=DIST / "assets"))

        @app.get("/creators")
        @app.get("/creators/{creator_id}")
        async def entry() -> FileResponse:
            return FileResponse(DIST / "index.html")

        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if serving.done():
                        raise RuntimeError("临时 API 未就绪")
                    await asyncio.sleep(0.05)
            async with async_playwright() as driver:
                browser = await driver.chromium.launch(channel="chrome", chromium_sandbox=True)
                context = await browser.new_context()
                page = await context.new_page()
                page.set_default_timeout(8000)
                await page.goto(origin + "/creators")
                if os.environ.get("M101_JOINT") == "1":
                    for creator, address in (
                        ("抖音重登", "666"),
                        ("联合重启", "123"),
                    ):
                        entry = page.locator("article").filter(has_text=creator)
                        await expect(entry.locator('a[href^="http"]')).to_have_count(0)
                        await page.get_by_role("link", name=re.compile(creator)).click()
                        await expect(page.get_by_text(address, exact=True)).to_be_visible()
                        await expect(page.get_by_text("已绑定", exact=True)).to_be_visible()
                        await expect(page.locator('article a[href^="http"]')).to_have_count(0)
                        await page.set_viewport_size({"width": 390, "height": 844})
                        assert await page.locator("article").evaluate(
                            "e=>e.scrollWidth<=e.clientWidth"
                        )
                        await page.set_viewport_size({"width": 1280, "height": 900})
                        await expect(page.get_by_text("开播状态")).to_have_count(0)
                        await expect(page.locator("article time")).to_have_count(0)
                        await page.goto(origin + "/creators")
                    print("通过：双平台长期地址，档案不展示开播状态和检测时间")
                await page.get_by_role("button", name="添加博主").click()
                await page.get_by_role("button", name="只建档案").click()
                await page.get_by_role("textbox", name="博主名称").fill("本机测试博主")
                await page.get_by_role("button", name="创建档案").click()
                await expect(page.get_by_text("尚未绑定平台账号")).to_be_visible()
                await expect(page.get_by_test_id("platform-auth-trigger")).to_contain_text("模拟")
                await page.get_by_role("button", name="添加平台账号").click()
                await expect(
                    page.get_by_text(re.compile("右下角的授权状态为模拟数据"))
                ).to_be_visible()
                await page.get_by_label("博主主页地址").fill("https://space.bilibili.com/91")
                await expect(page.get_by_role("button", name="核验并绑定")).to_be_disabled()
                print("通过：离线预览显示添加账号入口，模拟授权不能绑定")
                second = await context.new_page()
                await second.goto(page.url)
                await second.get_by_role("button", name="编辑博主名称").click()
                await second.get_by_role("textbox", name="博主名称").fill("旧页草稿")
                await page.get_by_role("button", name="编辑博主名称").click()
                await page.get_by_role("textbox", name="博主名称").fill("已更新的博主")
                await page.get_by_role("button", name="保存名称").click()
                await expect(page.get_by_role("heading", name="已更新的博主")).to_be_visible()
                async with second.expect_response(lambda r: r.request.method == "PATCH") as event:
                    await second.get_by_role("button", name="保存名称").click()
                assert (await event.value).status == 412
                await expect(second.get_by_role("textbox", name="博主名称")).to_have_value(
                    "旧页草稿"
                )
                await page.get_by_role("button", name="停用博主").click()
                await page.get_by_role("button", name="确认停用").click()
                await expect(page.get_by_role("button", name="启用博主")).to_be_visible()
                await page.reload()
                await expect(page.get_by_role("heading", name="已更新的博主")).to_be_visible()
                await expect(page.get_by_role("button", name="启用博主")).to_be_visible()
                await browser.close()
                print("通过：本地创建、双页编辑冲突、保留草稿、停用与刷新回读")
        finally:
            server.should_exit = True
            await serving
            await runtime.close()


if __name__ == "__main__":
    asyncio.run(check())
