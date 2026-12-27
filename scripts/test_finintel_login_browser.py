"""仅从授权终端验收本机页面。--preflight 仅核对登录页，不输入密码。"""

import getpass
import logging
import os
import re
import sys
import warnings
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import Page, Route, sync_playwright
from playwright.sync_api import TimeoutError as BrowserTimeout

ORIGIN = "http://127.0.0.1:8080"
API = "/api/v1/"
LOGIN = API + "session/login"
SIZES = ((1440, 900), (390, 844))
READS = re.compile(
    r"/api/v1/(session|health|snapshot|creators(?:/[a-f0-9-]{36}(?:/accounts)?)?|credentials|"
    # 仅状态 DTO，服务端不解密供应商密钥。禁止运行配置、历史、发布等入口。
    r"external-services(?:/deepseek-credential|/financial-credentials)?|"
    r"live-monitors|notifications(?:/health)?|"
    r"tasks(?:/[a-f0-9-]{36}(?:/attempts|/trace)?)?|live-sessions(?:/[a-f0-9-]{36}(?:/playback)?)?|"
    r"contents/[a-f0-9-]{36}/(?:transcript|timeline|live-summary))"
)


def mark(label: str, value: bool | int) -> None:
    print(f"{label}={value}", flush=True)


ZONE = ZoneInfo("Asia/Shanghai")


def day_bounds(query: str, day: date) -> bool:
    values = parse_qs(query, keep_blank_values=True)
    for key, expected in (("from", day), ("to", day + timedelta(days=1))):
        if len(values.get(key, [])) != 1:
            return False
        try:
            stamp = datetime.fromisoformat(values[key][0])
        except ValueError:
            return False
        if stamp.tzinfo is None or stamp.astimezone(ZONE) != datetime.combine(
            expected, datetime.min.time(), ZONE
        ):
            return False
    return True


def report_check(registered: bool, visible: bool) -> bool:
    # stage_health 不承诺返回仅面向合成样本的 live.partial_report。
    # 一旦接口声明相应阶段，页面必须能看到该阶段。
    mark("report_optional", not registered)
    mark("report_not_triggered", not registered and not visible)
    return not registered or visible


def endpoint(path: str) -> str:
    if path.startswith(API + "live-sessions"):
        if path.endswith("/playback"):
            return "playback_index"
        if "/archive-hls/" in path:
            return "archive_playlist"
        return "live_list" if path == API + "live-sessions" else "live_detail"
    if path.startswith(API + "contents/"):
        return (
            path.rsplit("/", 1)[1].replace("-", "_")
            if path.endswith(("/timeline", "/live-summary", "/transcript"))
            else "content"
        )
    for group in ("tasks", "creators", "session", "external-services"):
        if path.startswith(API + group):
            return group.replace("-", "_")
    return "asset" if path.startswith("/assets/") else "other"


def failure_kind(exc: Exception) -> str:
    if isinstance(exc, BrowserTimeout):
        return "timeout"
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return "shape"
    # 只映射固定枚举。Playwright 异常可带请求头、查询或响应内容。
    for marker, reason in (
        ("ERR_ABORTED", "aborted"),
        ("Target page, context or browser has been closed", "closed"),
        ("ECONNRESET", "reset"),
        ("ECONNREFUSED", "refused"),
        ("socket hang up", "hangup"),
        ("Timeout ", "timeout"),
        ("Request context disposed", "disposed"),
        ("already handled", "handled"),
        ("No resource with given identifier", "gone"),
    ):
        if marker in str(exc):
            return reason
    return "playwright" if isinstance(exc, BrowserError) else "unknown"


class Guard:
    def __init__(self) -> None:
        self.errors: Counter[str] = Counter()
        self.allow_login = False
        self.logged = False
        self.session = False
        self.day = datetime.now(ZONE).date()
        self.scoped = False
        self.in_range = False
        self.scoped_ids: set[str] = set()
        self.target = ""
        self.today_ids: set[str] = set()
        self.denied: Counter[str] = Counter()
        self.report_stage = False
        self.target_verified = False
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
        elif (
            path.startswith(API)
            and not READS.fullmatch(path)
            and not (
                self.target_verified
                and not url.query
                and re.fullmatch(
                    API
                    + "live-sessions/"
                    + self.target
                    + r"/archive-hls/[a-f0-9-]{36}/index[.]m3u8",
                    path,
                )
            )
        ):
            # 头像可能经采集器外呼。媒体、长连接及未识别路由也不放行。
            if path == API + "auth-sessions/verification":
                # 该接口走采集器，验收不接管或探查平台授权。
                kind = "auth_verification"
            elif path.endswith("/avatar"):
                kind = "avatar"
            elif path == API + "stream":
                kind = "stream"
            elif "/archive-hls/" in path or "/playback/" in path:
                # TS 和派生片段服务端会写 MediaHold 并生成临时文件。
                kind = "archive_part" if "/archive-hls/" in path else "derived_clip"
            elif request.resource_type in {"media", "image"} or "/media/" in path:
                kind = "media"
            else:
                family = path.removeprefix(API).split("/")[0]
                kind = (
                    family
                    if family
                    in {
                        "contents",
                        "live-sessions",
                        "accounts",
                        "tasks",
                        "notifications",
                        "creators",
                        "reports",
                        "settings",
                        "external-services",
                        "glossary",
                        "documents",
                        "auth-sessions",
                        "user",
                        "events",
                        "prompts",
                        "system",
                        "search",
                        "ai",
                        "agents",
                        "budgets",
                        "providers",
                        "preferences",
                        "transcripts",
                        "workflows",
                        "runtime",
                        "audit",
                        "platform-accounts",
                        "overview",
                        "monitoring",
                        "platforms",
                        "usage",
                    }
                    else "other"
                )
                self.errors["unexpected_reads"] += 1
            self.denied[kind.replace("-", "_")] += 1
            self.errors["reads_blocked"] += 1
            route.abort()
            return
        elif not path.startswith(API) and not (
            path.startswith("/assets/")
            or path in ("/", "/live", "/creators", "/tasks")
            or re.fullmatch(r"/(?:live|tasks)/[a-f0-9-]{36}", path)
        ):
            self.denied["static_or_page"] += 1
            route.abort()
            return
        phase = "fetch"
        try:
            response = route.fetch(max_redirects=0, timeout=8000)
            phase = "inspect"
            if 300 <= response.status < 400:
                self.errors["redirects_blocked"] += 1
                route.abort()
                return
            if response.status >= 400:
                self.errors["http_errors"] += 1
                self.errors[f"failed_{endpoint(path)}_http_{response.status}"] += 1
            elif path == API + "session" or path == LOGIN:
                data = response.json()
                self.session = data.get("password_required") is True and bool(
                    data.get("csrf_token")
                )
                self.logged = data.get("authenticated") is True
            elif path == API + "live-sessions":
                rows = response.json()["items"]
                scoped = day_bounds(url.query, self.day)
                if scoped:
                    self.scoped = True
                    self.scoped_ids = {str(UUID(item["id"])) for item in rows}
                    self.in_range = all(
                        datetime.fromisoformat(item["detected_at"]).astimezone(ZONE).date()
                        == self.day
                        for item in rows
                    )
                for row in rows:
                    moment = datetime.fromisoformat(row["detected_at"])
                    if moment.astimezone(ZONE).date() == self.day:
                        self.today_ids.add(str(UUID(row["id"])))
                    if (
                        row["platform"] == "bilibili"
                        and row["session_state"] == "CLOSED"
                        and "申明辉" in (row["creator_name"], row.get("platform_nickname"))
                        and row["id"] in self.today_ids
                        and row.get("ended_at")
                        and datetime.fromisoformat(row["ended_at"]).astimezone(ZONE).date()
                        == self.day
                    ):
                        self.target = self.target or str(UUID(row["id"]))
            elif self.target and path == API + "live-sessions/" + self.target:
                detail = response.json()
                self.target_verified = (
                    detail["id"] == self.target
                    and detail["platform"] == "bilibili"
                    and detail["session_state"] == "CLOSED"
                    and self.target in self.today_ids
                    and "申明辉" in (detail.get("creator_name"), detail.get("platform_nickname"))
                    and datetime.fromisoformat(detail["detected_at"]).astimezone(ZONE).date()
                    == self.day
                    and datetime.fromisoformat(detail["ended_at"]).astimezone(ZONE).date()
                    == self.day
                )
                self.report_stage = any(
                    item.get("kind") in {"live.partial_report", "live.partial_report.index"}
                    for item in detail.get("stage_health", [])
                )
                mark("today_closed_verified", self.target_verified)
                mark("report_stage_registered", self.report_stage)
            if response.status == 200:
                self.loaded[path] += 1
            phase = "fulfill"
            route.fulfill(response=response)
        except Exception as exc:
            self.errors["request_errors"] += 1
            self.errors[f"failed_{endpoint(path)}_{phase}_{failure_kind(exc)}"] += 1
            try:
                route.abort()
            except BrowserError:
                self.errors["failed_abort"] += 1


def measure(page: Page, name: str) -> bool:
    page.wait_for_timeout(300)
    overflow = int(page.evaluate("Math.max(0,document.documentElement.scrollWidth-innerWidth)"))
    mark(name + "_overflow", overflow)
    alerts = page.locator("[role=alert]:visible").count()
    mark(name + "_alerts", alerts)
    if alerts:
        nodes = page.locator("[role=alert]:visible")
        for category, pattern in (
            ("media", "媒体|视频|回放|播放|录像|播放器|分片加载"),
            ("transcript", "逐字稿|校对|转写"),
            ("summary", "总结|报告|摘要"),
            ("timeline", "时间轴"),
            ("connection", "断开|连接|网络|实时更新"),
            ("access", "认证|授权|登录|权限"),
            ("read", "读取|加载|获取失败"),
        ):
            count = nodes.filter(has_text=re.compile(pattern)).count()
            if count:
                mark(name + "_alert_" + category, count)
        mark(
            name + "_dialog_alerts_only", page.locator("[role=dialog] [role=alert]:visible").count()
        )
    workspace = page.locator("#app-workspace")
    inner = (
        workspace.evaluate("el=>Math.max(0,el.scrollWidth-el.clientWidth)")
        if workspace.count()
        else 0
    )
    mark(name + "_workspace_overflow", inner)
    return overflow == 0 and inner <= 1 and not alerts


def visit(page: Page, guard: Guard, name: str, path: str, label: str, api: str) -> bool:
    before = guard.loaded[API + api]
    page.goto(ORIGIN + path, wait_until="domcontentloaded")
    selector = f'[aria-label="{label}"]:visible'
    if name == "today":
        selector += (
            ', [aria-label="全部直播记录"]:visible, [aria-label="来自总览的直播范围"]:visible, '
            'input[aria-label="搜索直播记录"]:visible, a[href^="/live/"]:visible'
        )
    page.locator(selector).first.wait_for(timeout=3000)
    for _ in range(30):
        if guard.loaded[API + api] > before:
            break
        page.wait_for_timeout(100)
    ready = guard.loaded[API + api] > before
    mark(name + "_loaded", ready)
    layout = measure(page, name)
    if name == "today":
        scoped = page.locator('[aria-label="总览直播记录"]:visible').count() > 0
        bounds = page.locator('[aria-label="来自总览的直播范围"]:visible').filter(
            has_text=guard.day.isoformat()
        )
        displayed = sum(
            page.locator(f'a[href^="/live/{sid}"]:visible').count() > 0 for sid in guard.scoped_ids
        )
        mark("today_scoped", scoped)
        mark("today_query_scoped", guard.scoped)
        mark("today_in_range", guard.in_range)
        mark("today_rows", displayed)
        ready &= (
            scoped
            and bounds.count() == 1
            and guard.scoped
            and guard.in_range
            and (displayed > 0 or not guard.scoped_ids)
        )
    return layout and ready


def step(name: str, check: Callable[[], bool]) -> bool:
    try:
        ok = check()
    except BrowserTimeout:
        mark(name + "_timeout", True)
        ok = False
    except Exception:
        mark(name + "_error", True)
        ok = False
    mark(name + "_ok", ok)
    return ok


def inspect_pages(page: Page, guard: Guard) -> bool:
    today = guard.day.isoformat()
    guard.scoped = guard.in_range = False
    guard.scoped_ids.clear()
    daily = f"/live?from=overview&start={today}&end={today}"
    guard.today_ids.clear()
    guard.target = ""
    guard.target_verified = False
    guard.report_stage = False
    ok = step(
        "creators", lambda: visit(page, guard, "creators", "/creators", "博主列表", "creators")
    )
    ok &= step("today", lambda: visit(page, guard, "today", daily, "总览直播记录", "live-sessions"))

    def find_closed() -> bool:
        if not guard.target:
            # 页面分页或旧版筛选不包含目标时，仅补查最多三条已结束的同名 B 站记录。
            # 经过同一浏览器路由守卫，禁止跳转，结果仅用于核对场次归属。
            page.evaluate("""async () => {
              const q = new URLSearchParams({
                state:"CLOSED",platform:"bilibili",q:"申明辉",limit:"3"});
              const response = await fetch("/api/v1/live-sessions?"+q,{redirect:"error"});
              return response.ok;
            }""")
        return bool(guard.target)

    def detail() -> bool:
        if not guard.target:
            return False
        page.goto(ORIGIN + "/live/" + guard.target, wait_until="domcontentloaded")
        page.locator(
            '[data-live-detail], button[aria-label="录制诊断"], button[aria-label="AI 处理进度"]'
        ).first.wait_for()
        page.locator(
            'button[aria-label="录制诊断"], button[aria-label="AI 处理进度"]'
        ).first.wait_for()
        return measure(page, "detail") and guard.target_verified

    def panel(title: str, fields: dict[str, str]) -> bool:
        if not guard.target or urlsplit(page.url).path != "/live/" + guard.target:
            return False
        try:
            page.get_by_role("button", name=title, exact=True).click(timeout=2300)
            dialog = page.get_by_role("dialog").last
            dialog.wait_for(timeout=1800)
            good = measure(page, next(iter(fields)) + "_dialog")
            for key, pattern in fields.items():
                seen = dialog.get_by_text(re.compile(pattern)).first.is_visible()
                mark(key + "_visible", seen)
                good &= report_check(guard.report_stage, seen) if key == "report" else seen
            return good
        finally:
            if page.get_by_role("dialog").count():
                page.keyboard.press("Escape")
                page.get_by_role("dialog").last.wait_for(state="hidden", timeout=1500)

    def go_back() -> bool:
        if not guard.target or urlsplit(page.url).path != "/live/" + guard.target:
            return False
        page.go_back(wait_until="domcontentloaded")
        page.locator(
            '[aria-label="总览直播记录"]:visible, [aria-label="全部直播记录"]:visible, '
            'a[href^="/live/"]:visible'
        ).first.wait_for()
        mark("back_today", page.url.startswith(ORIGIN + daily))
        return measure(page, "back") and page.url.startswith(ORIGIN + daily)

    def refresh() -> bool:
        if urlsplit(page.url).path != "/tasks":
            return False
        before = guard.loaded[API + "tasks"]
        page.reload(wait_until="domcontentloaded")
        page.locator('[aria-label="任务列表"]:visible').first.wait_for()
        for _ in range(30):
            if guard.loaded[API + "tasks"] > before:
                break
            page.wait_for_timeout(100)
        return measure(page, "refresh") and guard.loaded[API + "tasks"] > before

    ok &= step("closed_bilibili", find_closed)
    ok &= step("detail", detail)
    ok &= step(
        "recording",
        lambda: panel("录制诊断", {"recording": "录制结果与核验|尚未创建录制|暂无录制核验记录"}),
    )
    ok &= step(
        "processing",
        lambda: panel(
            "AI 处理进度",
            {
                "asr": "转写|语音识别",
                "correction": "校对",
                "segments": "分段",
                "report": "阶段报告|报告索引",
                "summary": "整场总结|直播总结",
            },
        ),
    )
    ok &= step("back", go_back)
    ok &= step("tasks", lambda: visit(page, guard, "tasks", "/tasks", "任务列表", "tasks"))
    ok &= step("refresh", refresh)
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
            for kind, count in sorted(guard.errors.items()):
                if kind.startswith("failed_"):
                    mark(kind, count)
            for kind, count in sorted(guard.denied.items()):
                mark("blocked_" + kind, count)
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
