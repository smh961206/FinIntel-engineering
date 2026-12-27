"""仅从授权终端验收本机页面。--preflight 仅核对登录页，不输入密码。"""

import getpass
import logging
import os
import re
import sys
import warnings
from collections import Counter
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from playwright.sync_api import Page, Route, sync_playwright

ORIGIN = "http://127.0.0.1:8080"
API = "/api/v1/"
LOGIN = API + "session/login"
SIZES = ((1440, 900), (390, 844))
READS = re.compile(
    r"/api/v1/(session|health|snapshot|creators|credentials|live-monitors|notifications(?:/health)?|"
    r"tasks|live-sessions(?:/[a-f0-9-]{36}(?:/playback)?)?|"
    r"contents/[a-f0-9-]{36}/(?:transcript|timeline|live-summary))"
)


def mark(label: str, value: bool | int) -> None:
    print(f"{label}={value}", flush=True)


class Guard:
    def __init__(self) -> None:
        self.errors: Counter[str] = Counter()
        self.allow_login = False
        self.logged = False
        self.session = False
        self.target = ""
        self.loaded: Counter[str] = Counter()

    def route(self, route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if url.scheme != "http" or url.netloc != "127.0.0.1:8080":
            self.errors["external_blocked"] += 1
            route.abort()
            return
        if request.method == "POST" and path == LOGIN and self.allow_login and not url.query:
            self.allow_login = False
        elif request.method != "GET":
            self.errors["writes_blocked"] += 1
            route.abort()
            return
        elif path.startswith(API) and not READS.fullmatch(path):
            self.errors["reads_blocked"] += 1
            route.abort()
            return
        elif not path.startswith(API) and not (
            path.startswith("/assets/")
            or path in ("/", "/live", "/creators", "/tasks")
            or re.fullmatch(r"/live/[a-f0-9-]{36}", path)
        ):
            route.abort()
            return
        try:
            response = route.fetch(max_redirects=0, timeout=8000)
            if 300 <= response.status < 400:
                self.errors["redirects_blocked"] += 1
                route.abort()
                return
            if response.status >= 400:
                self.errors["http_errors"] += 1
            elif path == API + "session" or path == LOGIN:
                data = response.json()
                self.session = data.get("password_required") is True and bool(
                    data.get("csrf_token")
                )
                self.logged = data.get("authenticated") is True
            elif path == API + "live-sessions":
                for row in response.json()["items"]:
                    if (
                        row["platform"] == "bilibili"
                        and row["session_state"] == "CLOSED"
                        and row["creator_name"] == "申明辉"
                        and row.get("ended_at")
                    ):
                        self.target = str(UUID(row["id"]))
                        break
            if response.status == 200:
                self.loaded[path] += 1
            route.fulfill(response=response)
        except Exception:
            self.errors["request_errors"] += 1
            route.abort()


def measure(page: Page, name: str) -> bool:
    page.wait_for_timeout(300)
    overflow = int(page.evaluate("Math.max(0,document.documentElement.scrollWidth-innerWidth)"))
    mark(name + "_overflow", overflow)
    alerts = page.locator("[role=alert]:visible").count()
    mark(name + "_alerts", alerts)
    return overflow == 0 and not alerts


def visit(page: Page, guard: Guard, name: str, path: str, label: str, api: str) -> bool:
    before = guard.loaded[API + api]
    page.goto(ORIGIN + path, wait_until="domcontentloaded")
    page.locator(f'[aria-label="{label}"]:visible').first.wait_for()
    for _ in range(30):
        if guard.loaded[API + api] > before:
            break
        page.wait_for_timeout(100)
    ready = guard.loaded[API + api] > before
    mark(name + "_loaded", ready)
    return measure(page, name) and ready


def inspect_pages(page: Page, guard: Guard) -> bool:
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    daily = f"/live?from=overview&start={today}&end={today}"
    ok = visit(page, guard, "creators", "/creators", "博主列表", "creators")
    ok &= visit(page, guard, "today", daily, "总览直播记录", "live-sessions")
    if not guard.target:
        page.locator('[aria-label="搜索直播记录"]').first.fill("申明辉")
        page.wait_for_timeout(950)
    mark("closed_bilibili", bool(guard.target))
    if guard.target:
        sid = guard.target
        page.goto(ORIGIN + "/live/" + sid, wait_until="domcontentloaded")
        page.get_by_role("button", name="AI 处理进度", exact=True).wait_for()
        ok &= measure(page, "detail")
        for name, fields in (
            ("录制诊断", (("recording", "录制结果与核验|尚未创建录制|暂无录制核验记录"),)),
            (
                "AI 处理进度",
                (
                    ("asr", "转写|语音识别"),
                    ("correction", "校对"),
                    ("segments", "分段"),
                    ("report", "阶段报告|报告索引"),
                    ("summary", "整场总结|直播总结"),
                ),
            ),
        ):
            page.get_by_role("button", name=name, exact=True).click()
            dialog = page.get_by_role("dialog").last
            dialog.wait_for()
            ok &= measure(page, fields[0][0] + "_dialog")
            for key, pattern in fields:
                seen = dialog.get_by_text(re.compile(pattern)).first.is_visible()
                mark(key + "_visible", seen)
                ok &= seen
            page.keyboard.press("Escape")
            dialog.wait_for(state="hidden")
        page.go_back(wait_until="domcontentloaded")
        returned = page.locator('[aria-label="总览直播记录"]').first
        returned.wait_for()
        mark("back_today", page.url.startswith(ORIGIN + daily))
        ok &= page.url.startswith(ORIGIN + daily) and measure(page, "back")
    else:
        ok = False
    ok &= visit(page, guard, "tasks", "/tasks", "任务列表", "tasks")
    page.reload(wait_until="domcontentloaded")
    page.locator('[aria-label="任务列表"]:visible').first.wait_for()
    ok &= measure(page, "refresh")
    return ok


def main() -> int:
    preflight = sys.argv[1:] == ["--preflight"]
    if (
        not preflight and (len(sys.argv) != 1 or not sys.stdin.isatty() or not sys.stderr.isatty())
    ) or os.environ.get("CODEX_SANDBOX") == "seatbelt":
        return 2
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("error", getpass.GetPassWarning)
    for key in ("DEBUG", "PWDEBUG", "NODE_DEBUG", "SSLKEYLOGFILE", "CHROME_LOG_FILE"):
        os.environ.pop(key, None)
    guard = Guard()
    success = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome",
            headless=True,
            chromium_sandbox=True,
            args=[
                "--disable-background-networking",
                "--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            ],
        )
        try:
            ctx = browser.new_context(
                service_workers="block",
                accept_downloads=False,
                viewport={"width": 1440, "height": 900},
                timezone_id="Asia/Shanghai",
            )
            ctx.route("**/*", guard.route)
            ctx.route_web_socket("**/*", lambda ws: ws.close())
            page = ctx.new_page()
            page.set_default_timeout(4500)
            page.on("pageerror", lambda _: guard.errors.update(["page_errors"]))
            page.goto(ORIGIN + "/creators", wait_until="domcontentloaded")
            field = page.locator("form input#local-password[type=password]")
            field.wait_for()
            button = page.get_by_role("button", name="进入 FinIntel", exact=True)
            button.wait_for()
            if (
                not guard.session
                or bool(guard.logged)
                or page.url != ORIGIN + "/creators"
                or page.title() != "FinIntel"
            ):
                return 1
            mark("login_form_ready", True)
            if preflight:
                for width, height in SIZES:
                    page.set_viewport_size({"width": width, "height": height})
                    success &= measure(page, f"login_{width}")
            else:
                password = getpass.getpass("FININTEL_PASSWORD_READY\n", stream=sys.stderr)
                if not password.strip() or len(password) > 4096:
                    return 2
                field.fill(password)
                del password
                guard.allow_login = True
                with page.expect_response(ORIGIN + LOGIN) as result:
                    button.click()
                mark("login_status", result.value.status)
                if result.value.status != 200 or not guard.logged:
                    return 1
                field.wait_for(state="hidden")
                for width, height in SIZES:
                    mark("width", width)
                    page.set_viewport_size({"width": width, "height": height})
                    try:
                        success &= inspect_pages(page, guard)
                    except Exception:
                        mark("view_complete", False)
                        success = False
            ctx.close()
        finally:
            browser.close()
            for key in (
                "page_errors",
                "http_errors",
                "request_errors",
                "external_blocked",
                "writes_blocked",
                "reads_blocked",
                "redirects_blocked",
            ):
                mark(key, guard.errors[key])
    return 0 if success and not (set(guard.errors) - {"reads_blocked"}) else 1


if __name__ == "__main__":
    try:
        status = main()
    except (Exception, KeyboardInterrupt):
        status = 1
    mark("browser_ok", status == 0)
    raise SystemExit(status)
