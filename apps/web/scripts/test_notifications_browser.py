"""M1-09 仅用静态包与合成响应验收通知、键盘及窄屏。"""

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from browser_preflight import require_local_browser
from config_status import CONFIG_STATUS_API
from playwright.sync_api import Browser, Locator, Route, expect, sync_playwright

WEB = Path(__file__).resolve().parents[1]
ORIGIN = "https://notifications.invalid"
ID = "10101010-0000-4000-8000-000000000001"


def check_bell(bell: Locator, unread: int, tone: str) -> None:
    # 已读只清除数字角标，异常提醒跟随是否解除。核对主题下实际绘制的颜色。
    expect(bell).to_have_attribute("href", "/notifications")
    expect(bell).to_have_accessible_name(re.compile(f"^通知中心，{unread} 条未读"))
    badge = "99+" if unread > 99 else str(unread) if unread else ""
    expect(bell).to_have_text(badge)
    color = bell.evaluate(
        """(el, tone) => {
          const probe = document.createElement('span');
          probe.style.color = getComputedStyle(el).getPropertyValue('--fi-' + tone);
          if (!probe.style.color) throw Error('未找到主题色 ' + tone);
          document.body.append(probe);
          const color = getComputedStyle(probe).color;
          probe.remove();
          return color;
        }""",
        tone,
    )
    expect(bell.locator("svg")).to_have_css("color", color)


def check_status_layout(footer: Locator, width: int) -> None:
    realtime = footer.get_by_role("status").filter(has_text="实时已连接")
    expect(realtime).to_be_in_viewport()
    expect(realtime).to_have_attribute("title", "实时已连接")
    expect(footer.get_by_test_id("platform-auth-trigger")).to_have_accessible_name(
        re.compile("已过期")
    )
    expect(footer.get_by_test_id("config-readiness-trigger")).to_have_accessible_name(
        "配置未齐"
    )
    # 费用或任务被相邻入口挤压时，整条状态栏仍可能没有横向滚动条。
    collisions = footer.evaluate("""bar => {
      const boxes = [...bar.querySelectorAll('a,button,[role=status]')]
        .filter(el => el.getClientRects().length && !el.parentElement.closest('button,a'))
        .map(el => {
          const {left,right} = el.getBoundingClientRect();
          const textEnd = getComputedStyle(el).overflowX === 'visible' ? left + el.scrollWidth : right;
          return {label:el.getAttribute('aria-label') || el.innerText, left, right:Math.max(right,textEnd)};
        }).sort((a,b) => a.left - b.left);
      return boxes.filter((box,i) => box.left < -1 || box.right > innerWidth + 1 ||
        (i && boxes[i - 1].right > box.left + 1));
    }""")
    assert not collisions, (width, collisions)


def verify(browser: Browser, bundle: Path, width: int, height: int) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=width < 768,
        has_touch=width < 768,
        service_workers="block",
        color_scheme="dark" if width in (320, 820) else "light",
        reduced_motion="reduce",
    )
    page = context.new_page()
    page.set_default_timeout(5000)
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    fixtures = json.loads(
        subprocess.check_output(
            [
                "node",
                "--experimental-strip-types",
                "-e",
                'import("./src/test/fixtures.ts").then(x=>console.log(JSON.stringify(x)))',
            ],
            cwd=WEB,
        )
    )
    latest = datetime.now(UTC).isoformat()
    notice = {
        "id": ID,
        "title": "直播监控恢复前需确认身份",
        "body": "合成测试说明" * 16 + "A" * 100,
        "target": "auth",
        "reason": "AUTH_VERIFY",
        "object_id": None,
        "platform": "douyin",
        "severity": "critical",
        "created_at": latest,
        "last_seen_at": latest,
        "occurrences": 2,
        "resolved_at": None,
        "resolution": None,
        "revision": 1,
        "read_at": None,
    }
    health = {
        "checked_at": latest,
        "status": "attention",
        "active": 1,
        "critical": 1,
        "unread": 1,
    }
    api = {
        **CONFIG_STATUS_API,
        "/api/v1/session": fixtures["sessionFixture"],
        "/api/v1/health": fixtures["healthFixture"],
        "/api/v1/snapshot": fixtures["snapshotFixture"],
        "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
        "/api/v1/notifications": {"total": 1, "items": [notice], "next_cursor": None},
        "/api/v1/notifications/health": health,
        "/api/v1/notifications/" + ID: notice,
    }

    def intercept(route: Route) -> None:
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if parsed.netloc != "notifications.invalid":
            errors.append("非本地请求")
            route.abort()
        elif (
            path == "/api/v1/notifications/" + ID + "/read"
            and route.request.method == "POST"
        ):
            notice.update(read_at=latest, revision=2)
            health["unread"] = 0
            route.fulfill(json={"ok": True})
        elif route.request.method != "GET":
            errors.append("非预期写入")
            route.abort()
        elif path in {"/contents", "/notifications"}:
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/") and (
            bundle / path[1:]
        ).resolve().is_relative_to(bundle):
            route.fulfill(path=bundle / path[1:])
        elif path in api:
            route.fulfill(json=api[path])
        else:
            errors.append(path)
            route.abort()

    context.route("**/*", intercept)
    # 固定进入占用宽度最大的“实时已连接”，避免 204 断开后不断重连影响布局断言。
    context.add_init_script("""window.EventSource = class extends EventTarget {
      constructor() {
        super();
        queueMicrotask(() => this.onopen?.(new Event('open')));
      }
      close() {}
    }""")
    page.goto(ORIGIN + "/contents")
    header = page.get_by_role("banner")
    footer = page.get_by_role("contentinfo")
    bell = header.get_by_role("link", name=re.compile("^通知中心"))
    system = footer.get_by_role("button", name="业务异常 1", exact=True)
    expect(system).to_be_in_viewport()
    expect(header.locator('a[href^="/notifications"]')).to_have_count(1)
    expect(header).not_to_contain_text(re.compile("业务正常|业务异常|上次核验|巡检中"))
    expect(footer).to_contain_text("实时已连接")
    check_bell(bell, 1, "danger")
    system.focus()
    page.keyboard.press("Enter")
    details = page.get_by_role("dialog", name="系统状态")
    expect(details).to_contain_text("基础服务")
    expect(details).to_contain_text("业务巡检")
    expect(details).to_contain_text("上次核验")
    active = details.get_by_role("link", name="查看未解除异常")
    expect(active).to_have_attribute("href", "/notifications?filter=active")
    active.scroll_into_view_if_needed()
    expect(active).to_be_in_viewport()
    assert details.evaluate(
        "(el) => el.scrollWidth <= el.clientWidth+1 && el.getBoundingClientRect().right <= innerWidth+1"
    )
    if output := os.environ.get("FININTEL_UI_SCREENSHOTS"):
        page.screenshot(path=Path(output) / f"system-status-{width}.png")
    page.keyboard.press("Escape")
    expect(system).to_be_focused()
    bell.focus()
    page.keyboard.press("Enter")
    title = page.get_by_role("button", name=str(notice["title"]))
    expect(title).to_be_visible()
    title.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("dialog")).to_contain_text(str(notice["body"]))
    page.keyboard.press("Escape")
    expect(title).to_be_focused()
    page.get_by_role("button", name="标为已读").click()
    check_bell(bell, 0, "danger")
    expect(bell).to_have_accessible_name(re.compile("1 条未解除.*1 条紧急"))
    expect(system).to_be_visible()
    expect(page.get_by_text("1 条未解除", exact=True)).to_be_visible()
    # 静态包可能是正在发布的只读快照，证据只写入验收命令指定的目录。
    if output:
        page.screenshot(path=Path(output) / f"notifications-{width}.png")
    check_status_layout(footer, width)
    overflow = page.evaluate("""() => {
      const boxes = [document.documentElement,document.querySelector('header'),
        document.querySelector('main'),document.querySelector('article'),document.querySelector('footer')];
      const actions = [...document.querySelectorAll(
        'header button, header a, footer a, footer button, article a, article button'
      )];
      return [
        ...boxes.filter(el=>el && el.scrollWidth>el.clientWidth+1),
        ...actions.filter(el=>el.getBoundingClientRect().right>innerWidth+1)
      ].map(el => [el.tagName, el.getAttribute('aria-label'), el.clientWidth, el.scrollWidth]);
    }""")
    assert not overflow, (width, overflow)
    system.click()
    active.click()
    expect(details).to_have_count(0)
    expect(page).to_have_url(ORIGIN + "/notifications?filter=active")
    # 列表只给脱敏摘要，点击后才加载原文。长标题、无断词正文和尖括号按纯文本展示。
    health["critical"] = 0
    notice.update(
        title="时间轴文案待核对",
        body="场次 #10101010 · 时间轴 00:09:17。共 20 处，涉及处理术语。",
        target="live",
        reason="EDITORIAL_TIMELINE",
        object_id=ID,
        severity="warning",
        revision=3,
    )
    api["/api/v1/notifications/" + ID] = {
        **notice,
        "quality_issues": [
            {
                "location": f"时间轴 00:09:{i + 17}",
                "reasons": ["处理术语", "博主称谓"],
                "heading": "读稿延续" * 8,
                "text": "本窗主播提到 <合成测试> " + "X" * 200,
            }
            for i in range(20)
        ],
    }
    page.reload()
    expect(system).to_be_visible()
    check_bell(bell, 0, "warning")
    opener = page.get_by_role("button", name="查看问题原文")
    expect(page.get_by_role("link", name="查看场次正文")).to_have_attribute(
        "href", "/live/" + ID
    )
    expect(page.get_by_text("本窗主播", exact=False)).to_have_count(0)
    opener.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("本窗主播提到 <合成测试>")
    last = dialog.get_by_text("时间轴 00:09:36")
    last.scroll_into_view_if_needed()
    expect(last).to_be_in_viewport()
    assert dialog.evaluate(
        "(el) => el.scrollWidth <= el.clientWidth+1 && el.getBoundingClientRect().right <= innerWidth+1"
    )
    if output:
        page.screenshot(path=Path(output) / f"editorial-{width}.png")
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()
    # 边界宽度同时容纳最大角标、实时连接、配置和平台授权。
    health.update(active=105, unread=105)
    page.goto(ORIGIN + "/contents")
    expect(
        footer.get_by_role("button", name="业务异常 99+", exact=True)
    ).to_be_visible()
    check_bell(bell, 105, "warning")
    check_status_layout(footer, width)
    # 恢复不代替已读。即使接口仍返回 ok，过期的巡检也不能显示系统正常。
    health.update(status="ok", active=0, unread=1)
    page.reload()
    expect(footer.get_by_role("button", name="系统正常", exact=True)).to_be_visible()
    expect(header).not_to_contain_text(re.compile("系统正常|业务正常|上次核验"))
    check_bell(bell, 1, "text-secondary")
    health["checked_at"] = (datetime.now(UTC) - timedelta(seconds=100)).isoformat()
    page.reload()
    expect(footer.get_by_role("button", name="状态未知", exact=True)).to_be_visible()
    api["/api/v1/health"] = {**fixtures["healthFixture"], "status": "degraded"}
    page.reload()
    expect(footer.get_by_role("button", name="服务异常", exact=True)).to_be_visible()
    assert not errors, errors
    context.close()
    print(
        width, "系统状态、通知跳转、已读独立、过期与降级、键盘焦点、文案原文、窄屏通过"
    )


if __name__ == "__main__":
    require_local_browser()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            for width, height in [
                (320, 640),
                (360, 740),
                (390, 844),
                (640, 690),
                (768, 750),
                (820, 630),
                (1440, 900),
            ]:
                verify(browser, Path(sys.argv[1]).resolve(), width, height)
        finally:
            browser.close()
