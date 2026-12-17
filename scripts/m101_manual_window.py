"""仅限本机合成页面的交互实验，不接受外部 URL、凭据或浏览器连接。"""

import argparse
import asyncio
import fcntl
import os
import tempfile
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from playwright.async_api import Browser, Error, Page, Route, async_playwright

URL = "https://finintel-demo.invalid/"
HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>FinIntel · 离线交互实验</title>
<style>
body{background:#eef3f8;color:#15304a;font:18px system-ui;margin:10vh auto;width:min(88%,560px)}
main{padding:36px;background:white;border-radius:18px;box-shadow:0 12px 40px #19395812}
small{color:#176957}h1{font-size:26px}p{line-height:1.7}
button{background:#176957;color:white;padding:12px 20px;border:0;border-radius:8px;font:inherit}
button:last-child{background:#edf1f5;color:#15304a}button{cursor:pointer}
</style>
<main><small>FinIntel　/　离线演练　·　无真实登录</small>
<h1 id="title">1 / 3　模拟本人验证</h1>
<p id="note">请点击下方按钮。全程无需手机、密码或验证码。</p>
<p id="qr" hidden>【模拟二维码占位】无需扫码</p>
<button id="next">完成模拟验证</button> <button id="cancel">取消</button>
</main>
<script>
const get = id => document.getElementById(id);
let step = 0;
const stop = result => {
  get('qr').hidden = true;
  get('next').disabled = get('cancel').disabled = true;
  document.body.dataset.result = result;
};
document.addEventListener('securitypolicyviolation', () => stop('denied'));
get('cancel').onclick = e => { if (e.isTrusted) stop('cancelled'); };
get('next').onclick = e => {
  if (!e.isTrusted) return;
  if (++step === 1) {
    get('title').textContent = '2 / 3　模拟扫码';
    get('note').textContent = '点击下方按钮模拟扫码后再次要求本人验证。';
    get('qr').hidden = false;
    get('next').textContent = '模拟扫码';
  } else if (step === 2) {
    get('qr').hidden = true;
    document.body.dataset.candidate = 'synthetic';
    get('title').textContent = '3 / 3　再次模拟本人验证';
    get('note').textContent = '旧二维码已隐藏。完成后窗口自动关闭，不会保存任何授权。';
    get('next').textContent = '完成离线演练';
  } else stop('finished');
};
for (const event of ['copy','paste','cut','drop','dragover','contextmenu'])
  document.addEventListener(event, e => e.preventDefault());
</script></html>"""


# 只在合成文档中注入。原生窗口仍使用原 HTML。
FULLSCREEN = """
<script>
const panel = document.querySelector('main');
panel.hidden = true;
const gate = document.createElement('main');
gate.innerHTML = '<small>FinIntel　/　Chromium 离线演练</small>' +
  '<h1>全屏窗口测试</h1><p>仅使用模拟数据。按 Esc、退出全屏或切换窗口将结束演练。</p>' +
  '<button>进入全屏演练</button> <button>取消</button>';
document.body.append(gate);
let active = false;
const safe = () => document.fullscreenElement === document.documentElement &&
  document.hasFocus() && !document.hidden;
const deny = () => {
  active = false;
  panel.hidden = gate.hidden = true;
  stop('denied');
};
gate.lastElementChild.onclick = () => stop('cancelled');
gate.querySelector('button').onclick = async event => {
  if (!event.isTrusted || event.currentTarget.disabled) return;
  event.currentTarget.disabled = true;
  try {
    await document.documentElement.requestFullscreen();
    if (!safe() || document.body.dataset.result) return deny();
    active = true;
    gate.hidden = true;
    panel.hidden = false;
  } catch { deny(); }
};
panel.addEventListener('click', event => {
  if (!active || !safe()) {
    event.stopImmediatePropagation();
    deny();
  }
}, true);
window.addEventListener('blur', () => { if (active) deny(); });
for (const type of ['visibilitychange','fullscreenchange'])
  document.addEventListener(type, () => { if (active && !safe()) deny(); });
document.addEventListener('keydown', event => {
  if (active && (event.metaKey || event.ctrlKey || event.key === 'Escape')) deny();
});
</script>
"""


@contextmanager
def exclusive() -> Iterator[int]:
    directory = Path(tempfile.gettempdir())
    info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("需要当前用户私有临时目录")
    path = directory / "finintel-m101-demo.lock"
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield lock.fileno()


@asynccontextmanager
async def window(
    browser: Browser, *, fullscreen: bool = False
) -> AsyncIterator[tuple[Page, asyncio.Event]]:
    ctx = await browser.new_context(
        offline=True,
        no_viewport=fullscreen,
        service_workers="block",
        accept_downloads=False,
        locale="zh-CN",
    )
    try:
        page = await ctx.new_page()
        denied = asyncio.Event()
        served = False

        async def serve(route: Route) -> None:
            nonlocal served
            req = route.request
            if (
                served
                or req.url != URL
                or req.method != "GET"
                or req.resource_type != "document"
                or req.frame != page.main_frame
            ):
                denied.set()
                await route.abort()
                return
            served = True
            await route.fulfill(
                content_type="text/html; charset=utf-8",
                body=HTML.replace("<main>", "<main hidden>").replace(
                    "</html>", FULLSCREEN + "</html>"
                )
                if fullscreen
                else HTML,
                headers={
                    "Cache-Control": "no-store",
                    "Content-Security-Policy": (
                        "default-src 'none'; script-src 'unsafe-inline'; "
                        "style-src 'unsafe-inline'; "
                        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
                    ),
                    "Permissions-Policy": (
                        "clipboard-read=(), clipboard-write=(), camera=(), microphone=()"
                    ),
                },
            )

        await ctx.route("**/*", serve)
        await ctx.route_web_socket("**/*", lambda socket: socket.close())
        ctx.on("page", lambda _: denied.set())
        page.on("close", lambda _: denied.set())
        page.on("frameattached", lambda _: denied.set())
        page.on("framenavigated", lambda frame: None if frame.url == URL else denied.set())
        await page.goto(URL, timeout=5000)
        yield page, denied
    finally:
        await ctx.close()


async def run(browser: Browser, ttl: float = 300, *, fullscreen: bool = False) -> str:
    if not 0 < ttl <= 300:
        raise ValueError("有效期超出范围")
    try:
        async with asyncio.timeout(ttl), window(browser, fullscreen=fullscreen) as (page, denied):
            while not denied.is_set():
                result = await page.locator("body").get_attribute("data-result")
                if result is not None:
                    if (
                        result == "finished"
                        and page.url == URL
                        and page.context.pages == [page]
                        and (not fullscreen or await page.evaluate("active && safe()"))
                        and not denied.is_set()
                    ):
                        return "演练结束，未授权"
                    if result == "cancelled":
                        return "已取消"
                    break
                await asyncio.sleep(0.05)
    except TimeoutError:
        return "已超时"
    except Error:
        pass
    return "窗口关闭或隔离检查失败"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fullscreen", action="store_true")
    args = parser.parse_args()
    with exclusive():
        async with async_playwright() as driver:
            browser = await driver.chromium.launch(
                channel="chrome",
                headless=False,
                chromium_sandbox=True,
                args=["--host-resolver-rules=MAP * ~NOTFOUND"],
            )
            try:
                print(await run(browser, fullscreen=args.fullscreen))
            finally:
                await browser.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except BlockingIOError:
        print("已有离线演练窗口")
        raise SystemExit(1) from None
