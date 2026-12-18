"""仅在已核验的抖音根文档内，将可见验证控件交给扫码发起者。"""

import asyncio
from collections.abc import Callable

from playwright.async_api import ElementHandle, Locator, Page

from finintel.auth.handoff import ManualSession, Pointer

# 限于有实际控件的验证区。没有可操作内容时等页面加载，不截取整个视口。
REGION = """heading => {
  const safe = node => {
    const r = node.getBoundingClientRect();
    return r.width >= 180 && r.width <= 638 && r.height >= 80 && r.height <= 638 &&
      r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight &&
      node.querySelector('canvas,[role=slider],[class*=slide],[class*=puzzle],'+
                         'img[id*=captcha],img[class*=captcha]') &&
      !node.querySelector('input,textarea,iframe,video,[contenteditable],[aria-label*=二维码]') &&
      !/扫码登录|密码登录|手机号登录/.test(node.innerText);
  };
  for (let n = heading; n && n !== document.body; n = n.parentElement) {
    if (safe(n)) return n;
  }
  const widgets = [...document.querySelectorAll(
    '#captcha_container,#captcha-verify-container,#verify-bar-box,[id*=captcha][role=dialog]'
  )].filter(safe);
  return widgets.length === 1 ? widgets[0] : null;
}"""

CHECK = """(node, point) => {
  if (!node.isConnected ||
      node.querySelector('input,textarea,iframe,video,[contenteditable],[aria-label*=二维码]') ||
      /扫码登录|密码登录|手机号登录/.test(node.innerText)) return false;
  const r = node.getBoundingClientRect();
  const hit = (x,y) => {
    const el = document.elementFromPoint(x,y);
    return el && node.contains(el) && !el.closest('a,form,input,textarea,[contenteditable]');
  };
  if (point) return hit(point.x,point.y);
  return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight &&
    [.15,.5,.85].every(x => [.15,.5,.85].every(y => hit(r.x+r.width*x,r.y+r.height*y)));
}"""


async def operate(
    page: Page, heading: Locator, manual: ManualSession, check: Callable[[], None]
) -> None:
    """每次交接只允许一个手势。状态和目标由原页面确定。"""
    end = asyncio.get_running_loop().time() + 8
    while True:
        check()
        if not await heading.count():
            return
        handle = await heading.first.evaluate_handle(REGION)
        element = handle.as_element()
        if element is not None:
            break
        await handle.dispose()
        if asyncio.get_running_loop().time() >= end:
            raise OSError("未加载验证控件")
        await asyncio.sleep(0.2)
    try:
        await control(page, heading, manual, check, element)
    finally:
        await handle.dispose()


async def control(
    page: Page,
    heading: Locator,
    manual: ManualSession,
    check: Callable[[], None],
    element: ElementHandle,
) -> None:
    bounds = await element.bounding_box()
    if not bounds:
        raise OSError("验证区域不可见")
    x0, y0, width, height = (bounds[k] for k in ("x", "y", "width", "height"))
    pressed = False
    released = False
    lock = asyncio.Lock()

    async def current() -> bool:
        check()
        valid = (
            await heading.count() > 0
            and await element.bounding_box() == bounds
            and await element.evaluate(CHECK, None)
        )
        check()
        return bool(valid)

    async def redraw() -> bytes | None:
        async with lock:
            if released:
                return None
            return await snapshot()

    async def snapshot() -> bytes | None:
        if not await current():
            if pressed:
                raise OSError("操作期间验证区域已变更")
            return None
        image = await page.screenshot(clip=bounds, timeout=900, scale="css")
        if not await current():
            return None
        return image

    async def receive(event: Pointer) -> None:
        async with lock:
            await dispatch(event)

    async def dispatch(event: Pointer) -> None:
        nonlocal pressed, released
        x = x0 + (event.x + 0.5) * width / 320
        y = y0 + (event.y + 0.5) * height / 96
        point = {"x": x, "y": y}
        if not await current() or not await element.evaluate(CHECK, point):
            raise OSError("验证区域已变更")
        check()
        await page.mouse.move(x, y)
        if event.phase != "move":
            if not await current() or not await element.evaluate(CHECK, point):
                raise OSError("验证控件已变更")
            check()
            if event.phase == "down":
                await page.mouse.down()
                pressed = True
            else:
                pressed = False
                released = True
                await page.mouse.up()

    first = await redraw()
    if first is None:
        raise OSError("验证区域不可用")
    await manual.interact(first, receive, redraw=redraw)
    if pressed:
        raise OSError("操作中断")
