"""仅将抖音主文档或已核验的直属验证页内的可见控件交给扫码发起者。"""

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from urllib.parse import urlsplit

from playwright.async_api import ElementHandle, Error, Frame, Locator, Page

from finintel.auth.handoff import HandoffControl, ManualSession, Pointer

# 只匹配实际首页返回的验证子文档，不记录或重放其动态查询参数。
VERIFY_DOCUMENT = "2146c0cc280d94b9a4a4a940d5a1b8e211b8b8287768854511e3988389595944"


def verification_document(url: str) -> bool:
    if not url.startswith("https://") or "\\" in url or not url.isascii():
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return (
        parsed.netloc.endswith(".bytedance.com")
        and parsed.path == "/verifycenter/captcha/v2"
        and hashlib.sha256((parsed.netloc + parsed.path).encode()).hexdigest() == VERIFY_DOCUMENT
    )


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

# 只定位控件，不读取拼图或计算拖动目标。按控件浮点边界换算。
CONTROLS = r"""node => {
  const r = node.getBoundingClientRect();
  const result = [];
  const add = (kind, el) => {
    const b = el.getBoundingClientRect();
    if (b.width < 10 || b.height < 10 || b.left < r.left || b.right > r.right ||
        b.top < r.top || b.bottom > r.bottom || getComputedStyle(el).visibility !== 'visible')
      return false;
    const hit = document.elementFromPoint(b.x+b.width/2,b.y+b.height/2);
    if (!hit || !el.contains(hit) || hit.closest('a[href],form,input,textarea,[contenteditable]'))
      return false;
    const x = v => Math.min(320,Math.max(0,(v-r.left)*320/r.width));
    const y = v => Math.min(96,Math.max(0,(v-r.top)*96/r.height));
    result.push({kind,left:x(b.left),top:y(b.top),right:x(b.right),bottom:y(b.bottom)});
    return true;
  };
  const nodes = [...node.querySelectorAll('*')].filter(el => el instanceof HTMLElement);
  for (const [kind,label] of [['refresh','刷新']]) {
    for (const el of nodes) {
      const b = el.getBoundingClientRect();
      if (b.width > r.width*.4 || b.height > r.height*.2) continue;
      if ((el.innerText?.trim() === label || el.getAttribute('aria-label') === label) &&
          add(kind,el)) break;
    }
  }
  const handle = nodes.filter(el => {
    const b = el.getBoundingClientRect();
    if (b.width > r.width*.36 || b.height > r.height*.25 || b.width < 16 || b.height < 16)
      return false;
    const name = el.id+' '+el.className;
    return el.matches('[role=slider]') ||
      (b.y > r.y+r.height*.5 && b.y < r.y+r.height*.88 &&
       (/drag|slide|handle|knob/i.test(name) ||
        ['grab','ew-resize'].includes(getComputedStyle(el).cursor)));
  });
  handle.sort((a,b) => b.offsetWidth-a.offsetWidth).some(el => add('slider',el));
  return result;
}"""

CHECK = """(node, {point, embedded}) => {
  if ((embedded ? (window === top || parent !== top) : window !== top) ||
      !node.isConnected || node.ownerDocument !== document ||
      node.querySelector('input,textarea,iframe,video,[contenteditable],[aria-label*=二维码]') ||
      /扫码登录|密码登录|手机号登录/.test(node.innerText)) return false;
  const r = node.getBoundingClientRect();
  // 允许页面的其他框架正常加载，但不得截取覆盖在验证区域上的子页面。
  for (const frame of document.querySelectorAll('iframe,frame,object,embed')) {
    const b = frame.getBoundingClientRect();
    if (!b.width || !b.height || b.right <= r.left || b.left >= r.right ||
        b.bottom <= r.top || b.top >= r.bottom) continue;
    const style = getComputedStyle(frame);
    if (style.visibility === 'visible' &&
        (style.opacity !== '0' || style.pointerEvents !== 'none')) return false;
  }
  const hit = (x,y) => {
    const el = document.elementFromPoint(x,y);
    return el && node.contains(el) && !el.closest('a[href],form,input,textarea,[contenteditable]');
  };
  if (point) return hit(r.x+r.width*point.u, r.y+r.height*point.v);
  return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight &&
    [.15,.5,.85].every(x => [.15,.5,.85].every(y => hit(r.x+r.width*x,r.y+r.height*y)));
}"""

# iframe 所在的主文档也必须命中同一个元素。允许居中平移，不允许旋转或缩放。
OWNER = """(frame, {box:b, point}) => {
  if (window !== top || !frame.isConnected || frame.tagName !== 'IFRAME') return false;
  const r = frame.getBoundingClientRect();
  if (frame.clientLeft || frame.clientTop ||
      Math.abs(r.width-frame.clientWidth) > .5 || Math.abs(r.height-frame.clientHeight) > .5 ||
      b.x < r.left-.5 || b.y < r.top-.5 || b.x+b.width > r.right+.5 ||
      b.y+b.height > r.bottom+.5 || b.x < 0 || b.y < 0 ||
      b.x+b.width > innerWidth || b.y+b.height > innerHeight) return false;
  for (let n=frame; n; n=n.parentElement) {
    const s = getComputedStyle(n);
    if (s.visibility !== 'visible' || s.opacity !== '1' || s.pointerEvents === 'none') return false;
    if (s.transform !== 'none') {
      const m = new DOMMatrixReadOnly(s.transform);
      if (!m.is2D || m.a !== 1 || m.d !== 1 || m.b || m.c) return false;
    }
  }
  const hit = (u,v) => document.elementFromPoint(b.x+u*b.width,b.y+v*b.height) === frame;
  if (point) return hit(point.u,point.v);
  return [.05,.5,.95].every(u => [.05,.5,.95].every(v => hit(u,v)));
}"""


async def operate(
    page: Page,
    heading: Locator,
    manual: ManualSession,
    check: Callable[[], None],
    *,
    frame: Frame | None = None,
    after_release: Callable[[], Awaitable[None]] | None = None,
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
    owner = None
    try:
        if frame:
            if frame.parent_frame != page.main_frame or not verification_document(frame.url):
                raise OSError("验证来源发生变化")
            owner = await frame.frame_element()
        await control(page, heading, manual, check, element, frame, owner, after_release)
    finally:
        # 子文档可能已被官网移除。回收旧句柄失败不能覆盖交互本身的结果。
        if owner:
            with suppress(Error):
                await owner.dispose()
        with suppress(Error):
            await handle.dispose()


async def control(
    page: Page,
    heading: Locator,
    manual: ManualSession,
    check: Callable[[], None],
    element: ElementHandle,
    frame: Frame | None,
    owner: ElementHandle | None,
    after_release: Callable[[], Awaitable[None]] | None = None,
) -> None:
    bounds = await element.bounding_box()
    if not bounds:
        raise OSError("验证区域不可见")
    x0, y0, width, height = (bounds[k] for k in ("x", "y", "width", "height"))
    target: HandoffControl | None = None
    pressed = False
    released = False
    lock = asyncio.Lock()

    async def current(point: dict[str, float] | None = None) -> bool:
        check()
        valid = (
            await heading.count() > 0
            and await element.bounding_box() == bounds
            and await element.evaluate(CHECK, {"point": point, "embedded": frame is not None})
            and (owner is None or await owner.evaluate(OWNER, {"box": bounds, "point": point}))
        )
        check()
        return bool(valid)

    async def redraw() -> bytes | None:
        async with lock:
            if released:
                return None
            return await snapshot()

    async def controls() -> tuple[HandoffControl, ...]:
        return tuple(HandoffControl.model_validate(c) for c in await element.evaluate(CONTROLS))

    async def snapshot() -> bytes | None:
        if not await current():
            if pressed:
                raise OSError("操作期间验证区域已变更")
            return None
        image = await page.screenshot(
            clip=bounds,
            timeout=900,
            scale="css",
            mask=[
                (frame or page.main_frame).locator(
                    "xpath=//*[normalize-space(.)='反馈' or @aria-label='反馈']"
                )
            ],
            mask_color="#ffffff",
            style='[class*="feedback" i], [id*="feedback" i] {visibility:hidden!important}',
        )
        if not await current():
            return None
        if not pressed and not released:
            manual.controls = await controls()
        return image

    async def receive(event: Pointer) -> None:
        async with lock:
            await dispatch(event)

    async def dispatch(event: Pointer) -> None:
        nonlocal pressed, released, target
        u, v = event.point
        x = x0 + u * width / 320
        y = y0 + v * height / 96
        # 子文档内在局部坐标命中，主视口用绝对坐标发送本人的原始指针事件。
        point = {"u": u / 320, "v": v / 96}
        if not await current(point):
            raise OSError("验证区域已变更")
        if event.phase == "down":
            hits = [item for item in await controls() if item.contains(event)]
            if len(hits) != 1 or hits[0] not in manual.controls:
                raise OSError("未命中验证控件")
            target = hits[0]
        if not target:
            raise OSError("缺少验证控件")
        if target.kind != "slider" and (
            event.phase == "move" or not target.contains(event) or target not in await controls()
        ):
            raise OSError("验证按钮只支持原位点击")
        check()
        await page.mouse.move(x, y)
        if event.phase != "move":
            if not await current(point):
                raise OSError("验证控件已变更")
            check()
            if event.phase == "down":
                await page.mouse.down()
                pressed = True
            else:
                pressed = False
                released = True
                if target.kind == "slider":
                    manual.allow_submission()
                await page.mouse.up()

    first = await redraw()
    if first is None:
        raise OSError("验证区域不可用")
    manual.checking = True
    await manual.interact(first, receive, redraw=redraw)
    if pressed:
        raise OSError("操作中断")

    # 交互已经结束。只读回显原控件，不延长手势资格，不允许再次输入。
    if released:
        if after_release and target and target.kind == "slider":
            await after_release()
        loop = asyncio.get_running_loop()
        until = loop.time() + 0.6
        try:
            while loop.time() < until or manual.awaiting_submission:
                try:
                    feedback = await snapshot()
                except Error:
                    # 松手已送达，旧控件可随时卸载。只结束回显，交给 guard 重新查验。
                    # 手势发送、操作权和校验异常均不在此处重试。
                    logging.getLogger("finintel.auth.flow").warning(
                        "dy_flow run=%s step=verification_preview_changed", manual.diagnostic
                    )
                    check()
                    break
                if feedback is None:
                    break
                manual.preview(feedback)
                await asyncio.sleep(0.08)
        finally:
            manual.preview(None)
