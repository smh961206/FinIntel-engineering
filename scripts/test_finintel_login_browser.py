"""仅从授权终端验收本机页面。--preflight 仅核对登录页。
--local-media-preload 显式允许三场本机原生预载，可能产生临时 MediaHold 和转封装。
--sample-day 2026-12-27 单独核对已授权历史场次，今天的日期筛选始终独立验收。
"""

import getpass
import logging
import os
import re
import subprocess
import sys
import warnings
from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from finintel.recording.playback import LivePlayback, archive_playlist, archive_program
from finintel.timeline.summary_view import LiveTranscriptSummary, require_readable
from playwright.sync_api import BrowserContext, Locator, Page, Request, Route, sync_playwright
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import TimeoutError as BrowserTimeout

ORIGIN = "http://127.0.0.1:8080"
API = "/api/v1/"
LOGIN = API + "session/login"
SIZES = ((1440, 900), (390, 844))
FETCH_MS = 8000
SESSION_DETAIL = re.compile(r"/api/v1/live-sessions/[a-f0-9-]{36}")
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
SAMPLE_TITLE = "测试直播录制"
AUTHORIZED_SAMPLE = date(2026, 12, 27)


def on_day(value: object, day: date) -> bool:
    if not isinstance(value, str):
        return False
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return False
    return stamp.tzinfo is not None and stamp.astimezone(ZONE).date() == day


def sample_matches(row: dict[str, Any], day: date) -> bool:
    if (
        row.get("platform") != "bilibili"
        or row.get("session_state") != "CLOSED"
        or row.get("creator_name") != "申明辉"
        or row.get("title") != SAMPLE_TITLE
    ):
        return False
    return (
        on_day(row.get("detected_at"), day)
        and on_day(row.get("ended_at"), day)
        and (row.get("started_at") is None or on_day(row["started_at"], day))
    )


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
        if "/playback/" in path:
            return "derived_clip"
        if path.endswith(".ts"):
            return "archive_part"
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


def probe_kind(path: str, query: str) -> str:
    """只输出固定枚举。禁止把关键词、编号和分页游标拼进诊断。"""
    params = parse_qs(query)
    if path == API + "live-sessions":
        if "cursor" in params:
            return "live_cursor"
        if "from" in params or "to" in params:
            return "live_day_search" if "q" in params else "live_day"
        return "live_lookup" if "q" in params else "live_list"
    if path == API + "tasks":
        if "cursor" in params:
            return "tasks_cursor"
        if "q" in params:
            return "tasks_lookup" if params.get("limit") == ["3"] else "tasks_search"
        if "live_session_id" in params:
            return (
                "tasks_pending"
                if "focus" in params or "state" in params or "states" in params
                else "tasks_live"
            )
        return "tasks_filter" if "states" in params or "state" in params else "tasks_list"
    if path.startswith(API + "tasks/"):
        if path.endswith("/attempts"):
            return "task_attempts"
        return "task_trace" if path.endswith("/trace") else "task_detail"
    if path.endswith("/live-summary"):
        return "report"
    if PLAYBACK.fullmatch(path) or MEDIA.fullmatch(path):
        return endpoint(path)
    return "live_detail" if SESSION_DETAIL.fullmatch(path) else ""


def read_after(
    page: Page,
    name: str,
    path: str,
    action: Callable[[], object],
    query_matches: Callable[[str], bool] | None = None,
    *,
    detail_guard: "Guard | None" = None,
) -> bool:
    """先订阅，再触发。只等本次请求，旧响应不能替新页面报到。"""

    def matches(request: Request) -> bool:
        url = urlsplit(request.url)
        return (
            request.method == "GET"
            and url.scheme == "http"
            and url.netloc == "127.0.0.1:8080"
            and url.path == path
            and (query_matches is None or query_matches(url.query))
        )

    # 只对当前已绑定的关场详情识别组件重新挂载。列表、任务和其他 GET 不借用响应。
    binding = detail_guard.media.identity if detail_guard else None
    observed: list[Request] = []
    finished: set[Request] = set()
    deadline = 0.0
    second_page = ""

    def track(request: Request) -> None:
        nonlocal deadline, second_page
        if not matches(request):
            return
        if not observed:
            deadline = monotonic() + FETCH_MS / 1000
        if not observed or request.url == observed[0].url:
            observed.append(request)
            if len(observed) == 2 and current():
                second_page = page.url

    def complete(request: Request) -> None:
        if request in observed:
            finished.add(request)

    def current() -> bool:
        return bool(
            binding
            and detail_guard
            and detail_guard.logged
            and detail_guard.session
            and detail_guard.media.page is page
            and detail_guard.media.identity is binding
            and not detail_guard.media.stopped
            and path == API + "live-sessions/" + binding[0]
            and urlsplit(page.url)._replace(query="", fragment="").geturl()
            == ORIGIN + "/live/" + binding[0]
        )

    def replacement(first: Request) -> int:
        if not binding or not observed or observed[0] is not first or not current():
            return 0
        # 不重发点击或网络请求。等待同次操作的第二笔浏览器请求实际完成，
        # 即使它在第一笔 response() 返回前已完成也可识别。两笔共用首笔预算。
        while monotonic() < deadline and current():
            if len(observed) >= 2:
                second = observed[1]
                if (
                    len(observed) != 2
                    or second_page != page.url
                    or second is first
                    or second.failure
                    or any(
                        req.frame != page.main_frame
                        or req.redirected_from is not None
                        or req.is_navigation_request()
                        or req.resource_type not in {"fetch", "xhr"}
                        for req in (first, second)
                    )
                ):
                    return 0
                if second in finished:
                    response = second.response()
                    if (
                        response is None
                        or response.request is not second
                        or response.url != first.url
                    ):
                        return 0
                    if response.status != 200:
                        return response.status
                    data = response.json()
                    if (
                        monotonic() >= deadline
                        or not current()
                        or second_page != page.url
                        or len(observed) != 2
                        or not detail_guard
                        or not detail_guard.media.verified
                        or closed_identity(data) != binding
                        or (
                            binding == detail_guard.media.pinned.get("sample")
                            and not sample_matches(data, detail_guard.sample_day)
                        )
                    ):
                        return 0
                    mark(name + "_replacement_verified", True)
                    return 200
            page.wait_for_timeout(20)
        return 0

    if binding:
        page.on("request", track)
        page.on("requestfinished", complete)
    try:
        with page.expect_request(matches) as started:
            action()
        first = started.value
        response = first.response()
        status = response.status if response else 0
        if not response and binding:
            cancelled = first.failure == "net::ERR_ABORTED"
            mark(name + "_first_aborted", cancelled)
            if cancelled:
                status = replacement(first)
        mark(name + "_response", status)
        return status == 200
    finally:
        if binding:
            page.remove_listener("request", track)
            page.remove_listener("requestfinished", complete)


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


def readable_report(data: dict[str, Any]) -> bool:
    # 浏览器拿到的是完整阅读投影，不能套用通知允许省略原文的兼容例外。
    # 冻结 coverage 不在响应中，逐行一致性由服务端 published_summary 核验。
    rate = data.get("transcribed_bps")
    if data.get("simulated") is not False or (
        rate is not None and (type(rate) is not int or not 0 <= rate <= 10000)
    ):
        return False
    try:
        view = LiveTranscriptSummary.model_validate(data)
        require_readable(view)
    except ValueError:
        # 校验错误可能含原文，禁止记录异常详情。
        return False
    # 同时兼容尚未升级 ca499651 的本机验证包，拒绝倒置区间和空版本。
    return (
        bool(view.version.strip() and view.task_id)
        and all(0 <= item.start_ms < item.end_ms for item in view.citations)
        and all(
            gap.start_ms >= 0 and (gap.end_ms is None or gap.start_ms < gap.end_ms)
            for gap in view.gaps
        )
    )


def pending_scope(params: dict[str, list[str]], session: str, *, link: bool = False) -> bool:
    """旧链接可以规范化，但不能丢失场次或把待核验扩大成全部。"""
    if link and params.get("state") == ["partial"]:
        params = {**params, "state": ["PARTIAL_SUCCESS"]}
    required = {"state": ["PARTIAL_SUCCESS"], "states": ["PARTIAL_SUCCESS"], "focus": ["partial"]}
    return (
        bool(session)
        and params.get("live_session_id") == [session]
        and any(key in params for key in required)
        and all(params.get(key, value) == value for key, value in required.items())
    )


PLAYBACK = re.compile(r"/api/v1/live-sessions/([a-f0-9-]{36})/playback")
MEDIA = re.compile(
    r"/api/v1/live-sessions/([a-f0-9-]{36})/"
    r"(?:archive-hls/([a-f0-9-]{36})/(index[.]m3u8|(?:0|[1-9][0-9]{0,3})[.]ts)"
    r"|playback/([a-f0-9-]{36}))"
)
PRELOAD = "--local-media-preload"
MEDIA_LIMIT = 32  # 两个宽度合计，含清单和重试；跨页不重置。


def preload_ready() -> bool:
    """授权终端在主线运行。启动前及每次预载前复核，子进程不继承终端输入。"""
    root = Path(__file__).resolve().parents[1]

    def check(*cmd: str) -> bytes:
        return subprocess.run(
            cmd,
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=8,
        ).stdout

    try:
        if sys.platform != "darwin" or os.getloadavg()[0] >= (os.cpu_count() or 0):
            mark("preload_cpu_busy", True)
            return False
        free = re.search(rb"free percentage:\s*(\d+)%", check("/usr/bin/memory_pressure", "-Q"))
        if not free or int(free[1]) < 20:
            mark("preload_memory_busy", True)
            return False
        if check("/usr/bin/git", "branch", "--show-current").strip() != b"master":
            return False
        gate = "scripts/check_live_recovery.py"
        check(
            "/usr/bin/git", "diff", "--quiet", "HEAD", "--", gate, "scripts/" + Path(__file__).name
        )
        check(sys.executable, "-IB", gate, "--service", "collector")
        return True
    except (OSError, subprocess.SubprocessError):
        mark("preload_gate_unavailable_or_protected", True)
        return False


def closed_identity(row: dict[str, Any]) -> tuple[str, ...] | None:
    try:
        ended = datetime.fromisoformat(row["ended_at"])
        if (
            row["session_state"] != "CLOSED"
            or ended.tzinfo is None
            or row["platform"] not in ("bilibili", "douyin")
            or row.get("recording_state") not in {"STOPPED", "RECOVERED"}
        ):
            return None
        return (
            str(UUID(row["id"])),
            str(UUID(row["content_id"])),
            str(UUID(row["creator_id"])),
            row["platform"],
            ended.isoformat(),
        )
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


class PreloadGuard:
    """只接收当前页面已经取得的列表、详情和回放索引，不构造或主动发起媒体请求。"""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self.page: Page | None = None
        self.pinned: dict[str, tuple[str, ...]] = {}
        self.count = 0
        self.delivered: set[str] = set()
        self.stopped = False
        self.reset()

    def reset(self) -> None:
        self.identity: tuple[str, ...] | None = None
        self.verified = False
        self.index: LivePlayback | None = None
        self.playlists: set[str] = set()

    def select(self, key: str, row: dict[str, Any]) -> None:
        self.reset()
        identity = closed_identity(row)
        if not identity:
            return
        if key == "sample":
            if not sample_matches(row, AUTHORIZED_SAMPLE):
                return
        elif (
            key not in {"697109fc", "60f2c9e0"}
            or not identity[0].startswith(key)
            or (key == "60f2c9e0" and identity[3] != "bilibili")
        ):
            return
        if self.pinned.setdefault(key, identity) == identity:
            self.identity = identity

    def observe(self, path: str, data: dict[str, Any]) -> None:
        if not self.identity:
            return
        sid = self.identity[0]
        base = API + "live-sessions/" + sid
        if path == base:
            self.verified = closed_identity(data) == self.identity and (
                self.identity != self.pinned.get("sample")
                or sample_matches(data, AUTHORIZED_SAMPLE)
            )
            if not self.verified:
                self.reset()
        elif path == base + "/playback":
            previous = self.index
            self.index = None
            if data.get("session_id") != sid or data.get("live") is not None:
                self.reset()
                return
            index = LivePlayback.model_validate(data)
            if index != previous:
                self.playlists.clear()
            self.index = index

    def authorize(self, request: Request, match: re.Match[str]) -> bytes | None:
        """None 表示拒绝，非空字节仅用于比对正式服务端清单，不作为响应。"""
        sid, anchor, part, clip = match.groups()
        index = self.index
        if (
            self.stopped
            or not self.identity
            or self.identity[0] != sid
            or not self.verified
            or not index
            or str(index.session_id) != sid
            or request.url != ORIGIN + match[0]
            or request.method != "GET"
            or request.resource_type not in {"fetch", "xhr", "media"}
            or request.redirected_from is not None
            or request.is_navigation_request()
            or self.page is None
            or request.frame != self.page.main_frame
            or urlsplit(request.frame.url)._replace(query="", fragment="").geturl()
            != ORIGIN + "/live/" + sid
        ):
            return None
        if not self.enabled and (
            part != "index.m3u8" or self.identity != self.pinned.get("sample")
        ):
            return None
        if not any(
            span.kind == "VIDEO"
            and str(span.segment_id) == (anchor or clip)
            and span.end_ms is not None
            and span.end_ms > span.start_ms
            for span in index.items
        ):
            return None
        expected = b""
        if anchor:
            program = archive_program(index, UUID(anchor))
            if not program or str(program[0].segment_id) != anchor:
                return None
            if part == "index.m3u8":
                expected = archive_playlist(program)
            elif anchor not in self.playlists or int(part[:-3]) >= len(program):
                return None
        if self.count >= MEDIA_LIMIT:
            mark("preload_limit", True)
            self.stopped = True
            return None
        if self.enabled:
            # Hls.js 和 flv.js 分别使用 XHR / Fetch，原生 video 则为 media。
            if not request.frame.evaluate("""() => {
                const video = document.querySelector('video[aria-label="录像播放器"]');
                return !!video && video.paused && !video.autoplay;
            }"""):
                return None
            # evaluate 可让出控制权；期间发生换页、索引替换或其他请求耗尽预算时拒绝。
            if (
                self.index is not index
                or not self.verified
                or self.stopped
                or self.count >= MEDIA_LIMIT
                or urlsplit(request.frame.url)._replace(query="", fragment="").geturl()
                != ORIGIN + "/live/" + sid
            ):
                return None
            if not preload_ready():
                self.stopped = True
                return None
        self.count += 1
        return expected


class Guard:
    def __init__(self, sample_day: date | None = None, *, preload: bool = False) -> None:
        self.media = PreloadGuard(preload and sample_day == AUTHORIZED_SAMPLE)
        self.errors: Counter[str] = Counter()
        self.allow_login = False
        self.logged = False
        self.session = False
        self.day = datetime.now(ZONE).date()
        self.sample_day = sample_day or self.day
        self.list_day = self.day
        self.scoped = False
        self.in_range = False
        self.scoped_ids: set[str] = set()
        self.target = ""
        self.target_identity: tuple[str, str] | None = None
        self.denied: Counter[str] = Counter()
        self.report_stage = False
        self.target_verified = False
        self.read_number = 0
        self.active_reads = 0

        self.empty_ranges = False
        self.summary_ready = False
        # 只保留归属，不缓存正文。任务页可先读报告，详情页可先读场次。
        self.releases: dict[str, tuple[str, str]] = {}
        self.reports: dict[str, tuple[str, str]] = {}
        self.check_pending = False
        self.pending_queries = 0
        self.pending_mismatches = 0
        self.completed_filter = 0
        self.completed_rows_valid = False

    def clear_reports(self) -> None:
        self.media.reset()
        self.releases.clear()
        self.reports.clear()

    def report_matches(self, sid: str, *, publisher: str = "", chapter: str = "") -> bool:
        release = self.releases.get(sid)
        if not release:
            return False
        path, task = release
        return (
            bool(task)
            and self.reports.get(path) == (sid, task)
            and (not publisher or task == publisher)
            and task != chapter
        )

    @property
    def summary_readable(self) -> bool:
        return self.target_verified and self.summary_ready and self.report_matches(self.target)

    def observe(
        self, path: str, query: str, data: dict[str, Any], *, pending: bool | None = None
    ) -> None:
        self.media.observe(path, data)
        if path == API + "live-sessions":
            rows = data["items"]
            if not day_bounds(query, self.list_day):
                return
            self.scoped = True
            self.scoped_ids = {str(UUID(item["id"])) for item in rows}
            self.in_range = all(on_day(item["detected_at"], self.list_day) for item in rows)
            # 只从指定日期页面的精确标题搜索认领场次，不从全局列表或补查猜测。
            if self.list_day == self.sample_day and parse_qs(query).get("q") == [SAMPLE_TITLE]:
                matches = [r for r in rows if sample_matches(r, self.sample_day)]
                original = self.target, self.target_identity
                self.target = ""
                self.target_identity = None
                if self.in_range and len(matches) == 1 and not data.get("next_cursor"):
                    row = matches[0]
                    self.target_identity = (
                        str(UUID(row["creator_id"])),
                        str(UUID(row["content_id"])),
                    )
                    self.target = str(UUID(row["id"]))
                if original != (self.target, self.target_identity):
                    self.target_verified = False
                    self.clear_reports()
                    if self.target:
                        self.media.select("sample", matches[0])
        elif SESSION_DETAIL.fullmatch(path):
            sid = path.rsplit("/", 1)[1]
            detail = data
            progress = detail.get("analysis_progress") or {}
            previous = self.releases.pop(sid, None)
            if (
                detail.get("id") == sid
                and detail.get("session_state") == "CLOSED"
                and progress.get("summary_state") in {"READY", "PARTIAL"}
                and progress.get("task_id")
            ):
                report_path = API + "contents/" + str(UUID(detail["content_id"])) + "/live-summary"
                self.releases[sid] = (report_path, progress["task_id"])
            if previous and previous != self.releases.get(sid):
                self.reports.pop(previous[0], None)
            if sid != self.target:
                return
            self.target_verified = (
                detail["id"] == self.target
                and sample_matches(detail, self.sample_day)
                and self.target_identity == (detail.get("creator_id"), detail.get("content_id"))
            )
            mark("sample_closed_verified", self.target_verified)
            if not self.target_verified:
                return
            self.report_stage = any(
                item.get("kind") in {"live.partial_report", "live.partial_report.index"}
                for item in detail.get("stage_health", [])
            )
            mark("report_stage_registered", self.report_stage)

            self.empty_ranges = bool(progress.get("empty_asr_ranges"))
            self.summary_ready = progress.get("summary_state") == "READY"
        elif path.endswith("/live-summary"):
            self.reports.pop(path, None)
            expected_path = f"{API}contents/{data.get('content_id')}/live-summary"
            if path == expected_path and readable_report(data):
                self.reports[path] = (data["session_id"], data["task_id"])
        elif path == API + "tasks":
            params = parse_qs(query)
            check_pending = self.check_pending if pending is None else pending
            if check_pending:
                self.pending_queries += 1
                if not pending_scope(params, self.target) or any(
                    row["state"] != "PARTIAL_SUCCESS"
                    or (row.get("context") or {}).get("live_session_id") != self.target
                    for row in data["items"]
                ):
                    self.pending_mismatches += 1
            if "SUCCESS" in params.get("states", [""])[0].split(",") or params.get("state") == [
                "SUCCESS"
            ]:
                self.completed_filter += 1
                self.completed_rows_valid = all(row["state"] == "SUCCESS" for row in data["items"])

    def route(self, route: Route) -> None:
        self.active_reads += 1
        try:
            self._route(route)
        except Exception as exc:
            self.errors["request_errors"] += 1
            self.errors["failed_guard_" + failure_kind(exc)] += 1
            try:
                route.abort()
            except BrowserError:
                self.errors["failed_abort"] += 1
        finally:
            self.active_reads -= 1

    def _route(self, route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if url.scheme != "http" or url.netloc != "127.0.0.1:8080":
            self.errors["external_blocked"] += 1
            route.abort()
            return
        media = MEDIA.fullmatch(path)
        expected = None
        fetch_ms = FETCH_MS
        login = request.method == "POST" and path == LOGIN and self.allow_login and not url.query
        if login:
            self.allow_login = False
        elif request.method != "GET":
            self.errors["writes_blocked"] += 1
            route.abort()
            return
        elif media and self.logged and self.session and not url.query:
            # 窄屏可先用列表缓存渲染播放器。只等当前绑定的同源详情回执，
            # 由 Playwright 分派其他路由，不阻塞线程、不等待包含自身的 active_reads。
            identity, page = self.media.identity, self.media.page
            waiting = (
                self.media.enabled
                and not self.media.verified
                and not self.media.stopped
                and identity is not None
                and identity[0] == media[1]
                and self.media.index is not None
                and page is not None
                and request.frame == page.main_frame
            )
            started = monotonic()
            if waiting and page is not None:
                detail_url = ORIGIN + API + "live-sessions/" + media[1]
                try:
                    reply = page.wait_for_event(
                        "response",
                        lambda r: (
                            r.url == detail_url
                            and r.request.method == "GET"
                            and r.request.frame == page.main_frame
                        ),
                        timeout=FETCH_MS,
                    )
                    mark("preload_detail_status", reply.status)
                    if reply.status != 200:
                        self.errors["failed_preload_detail_status"] += 1
                        route.abort()
                        return
                except BrowserTimeout:
                    self.errors["failed_preload_detail_timeout"] += 1
                    route.abort()
                    return
            if self.logged and self.session and identity is self.media.identity:
                expected = self.media.authorize(request, media)
            if waiting:
                elapsed = int((monotonic() - started) * 1000)
                mark("preload_detail_wait_ms", elapsed)
                fetch_ms -= elapsed
                if fetch_ms <= 0:
                    self.errors["failed_preload_detail_timeout"] += 1
                    route.abort()
                    return
        if path.startswith(API) and not READS.fullmatch(path) and expected is None and not login:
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
                kind = endpoint(path) if media else "unrecognized_media"
                if self.media.enabled:
                    self.errors["failed_media_denied"] += 1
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
        pending = self.check_pending
        kind = probe_kind(path, url.query)
        if kind:
            self.read_number += 1
            tag = f"read_{self.read_number}_{kind}"
            mark(tag + "_inflight", self.active_reads)
            if path in (API + "live-sessions", API + "tasks"):
                params = parse_qs(url.query)
                mark(tag + "_summary", params.get("include_summary") == ["true"])
                mark(tag + "_small_lookup", params.get("limit") == ["3"])
        start = monotonic()
        response = None
        binding = self.media.identity
        media_index = self.media.index
        try:
            response = route.fetch(max_redirects=0, timeout=fetch_ms)
            phase = "inspect"
            if kind:
                mark(tag + "_fetch_ms", round((monotonic() - start) * 1000))
                mark(tag + "_status", response.status)
            if response.status != 200:
                if binding and path in {
                    API + "live-sessions/" + binding[0],
                    API + "live-sessions/" + binding[0] + "/playback",
                }:
                    self.media.reset()
                if path.endswith("/live-summary"):
                    self.reports.pop(path, None)
                elif SESSION_DETAIL.fullmatch(path):
                    sid = path.rsplit("/", 1)[1]
                    release = self.releases.pop(sid, None)
                    if release:
                        self.reports.pop(release[0], None)
                    if sid == self.target:
                        self.target_verified = False
            if 300 <= response.status < 400:
                self.errors["redirects_blocked"] += 1
                route.abort()
                return
            if response.status >= 400:
                self.errors["http_errors"] += 1
                self.errors[f"failed_{endpoint(path)}_http_{response.status}"] += 1
            elif media:
                phase = "media"
                if (
                    not binding
                    or binding is not self.media.identity
                    or not self.media.verified
                    or media_index != self.media.index
                ):
                    raise ValueError
                mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if expected:
                    if (
                        response.status != 200
                        or mime != "application/vnd.apple.mpegurl"
                        or response.body() != expected
                    ):
                        raise ValueError
                    self.media.playlists.add(media[2])
                elif (
                    response.status not in (200, 206)
                    or mime != ("video/mp4" if media[4] else "video/mp2t")
                    or int(response.headers.get("content-length", "0")) <= 0
                ):
                    raise ValueError
            elif path == API + "session" or path == LOGIN:
                data = response.json()
                self.session = data.get("password_required") is True and bool(
                    data.get("csrf_token")
                )
                self.logged = data.get("authenticated") is True
            elif response.status == 200 and (
                path == API + "live-sessions"
                or SESSION_DETAIL.fullmatch(path)
                or PLAYBACK.fullmatch(path)
                or path == API + "tasks"
                or path.endswith("/live-summary")
            ):
                data = response.json()
                if kind and path in (API + "live-sessions", API + "tasks"):
                    mark(tag + "_rows", len(data["items"]))
                    mark(tag + "_has_next", bool(data.get("next_cursor")))
                if (
                    not (PLAYBACK.fullmatch(path) or SESSION_DETAIL.fullmatch(path))
                    or binding is self.media.identity
                ):
                    self.observe(path, url.query, data, pending=pending)
            phase = "fulfill"
            route.fulfill(response=response)
            if media and not expected and response.status in (200, 206):
                self.media.delivered.add(media[1])
        except Exception as exc:
            if binding and path in {
                API + "live-sessions/" + binding[0],
                API + "live-sessions/" + binding[0] + "/playback",
            }:
                self.media.reset()
            if kind:
                mark(
                    tag + "_" + phase + "_" + failure_kind(exc) + "_ms",
                    round((monotonic() - start) * 1000),
                )
            self.errors["request_errors"] += 1
            self.errors[f"failed_{endpoint(path)}_{phase}_{failure_kind(exc)}"] += 1
            try:
                route.abort()
            except BrowserError:
                self.errors["failed_abort"] += 1
        finally:
            if media and response is not None:
                response.dispose()


def player_ready(page: Page, guard: Guard, sid: str) -> bool:
    """只观察页面原生预载。媒体响应到达和播放器可读取元数据必须同时成立。"""
    if not guard.media.enabled:
        return True
    ready = False
    if not guard.media.stopped:
        try:
            state = page.wait_for_function(
                """() => {
                const video = document.querySelector('video[aria-label="录像播放器"]');
                const alerts = [...document.querySelectorAll('[role=alert]')];
                if (video?.error || alerts.some(a => a.getClientRects().length)) return "error";
                return video && video.paused && !video.autoplay && video.readyState >= 1 && "ready";
            }""",
                timeout=FETCH_MS,
            )
            ready = state.json_value() == "ready"
        except BrowserTimeout:
            mark("preload_metadata_timeout", True)
    settled = drain_reads(page, guard)
    ready = ready and settled and sid in guard.media.delivered and guard.media.verified
    mark("preload_metadata_ready", ready)
    return ready


def measure(page: Page, name: str) -> bool:
    page.wait_for_timeout(300)
    overflow = int(page.evaluate("Math.max(0,document.documentElement.scrollWidth-innerWidth)"))
    mark(name + "_overflow", overflow)
    alerts = page.locator("[role=alert]:visible").count()
    mark(name + "_alerts", alerts)
    if alerts:
        nodes = page.locator("[role=alert]:visible")
        for category, pattern in (
            # Playback.clipFailure 的原生错误不提供 HTTP 状态。保留旧版加载失败
            # 的统计，但不能从旧文案里的“检查登录”推断 401 或 403。
            (
                "media",
                r"媒体|视频|回放|播放|录像|直播源暂不可用|直播片段暂不可用|(?<!后续)分片加载",
            ),
            ("clip_failed", "视频(?:加载|解码)失败"),
            ("clip_network", "视频加载失败，请检查网络连接"),
            ("clip_decode", "视频解码失败"),
            ("clip_format", "视频加载失败，录像暂不可用或浏览器不支持该格式"),
            # MediaVideo 在明确收到授权失败、资源过期时给出不同提示。
            ("playback_access", "登录已失效，请重新登录后播放|当前无权播放"),
            ("playback_login", "登录已失效，请重新登录后播放"),
            ("playback_forbidden", "当前无权播放"),
            ("playback_expired", "录像已过期"),
            ("playback_unsupported", r"浏览器不支持\s*HLS\s*播放"),
            ("stream_unavailable", "直播(?:源|片段)暂不可用"),
            ("playback_index", "录像索引读取失败"),
            ("transcript", "逐字稿|校对|转写|后续分片加载失败"),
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
    ready = read_after(
        page,
        name,
        API + api,
        lambda: page.goto(ORIGIN + path, wait_until="domcontentloaded"),
        (lambda query: day_bounds(query, guard.list_day) and "q" not in parse_qs(query))
        if api == "live-sessions"
        else None,
    )
    selector = f'[aria-label="{label}"]:visible'
    if name in {"today", "sample_day"}:
        selector += (
            ', [aria-label="全部直播记录"]:visible, [aria-label="来自总览的直播范围"]:visible, '
            'input[aria-label="搜索直播记录"]:visible, a[href^="/live/"]:visible'
        )
    page.locator(selector).first.wait_for(timeout=3000)
    mark(name + "_loaded", ready)
    layout = measure(page, name)
    if name in {"today", "sample_day"}:
        scoped = page.locator('[aria-label="总览直播记录"]:visible').count() > 0
        bounds = page.locator('[aria-label="来自总览的直播范围"]:visible').filter(
            has_text=guard.list_day.isoformat()
        )
        displayed = sum(
            page.locator(f'a[href^="/live/{sid}"]:visible').count() > 0 for sid in guard.scoped_ids
        )
        mark(name + "_scoped", scoped)
        mark(name + "_query_scoped", guard.scoped)
        mark(name + "_in_range", guard.in_range)
        mark(name + "_rows", displayed)
        ready &= (
            scoped
            and bounds.count() == 1
            and guard.scoped
            and guard.in_range
            and (
                displayed > 0
                if guard.scoped_ids
                else page.get_by_text("暂无直播会话", exact=True).is_visible()
                and not page.locator('a[href^="/live/"]:visible').count()
            )
        )
    return layout and ready


def step(name: str, check: Callable[[], bool]) -> bool:
    start = monotonic()
    try:
        ok = check()
    except BrowserTimeout:
        mark(name + "_timeout", True)
        ok = False
    except Exception as exc:
        mark(name + "_error", True)
        mark(name + "_error_" + failure_kind(exc), True)
        ok = False
    mark(name + "_ms", round((monotonic() - start) * 1000))
    mark(name + "_ok", ok)
    return ok


def live_tasks(page: Page, guard: Guard) -> bool:
    if not guard.target_verified:
        return False
    page.get_by_role("button", name="AI 处理进度", exact=True).click()
    link = page.get_by_role("dialog").get_by_role("link", name="查看本场全部任务", exact=True)
    if link.get_attribute("href") != "/tasks?live_session_id=" + guard.target:
        page.keyboard.press("Escape")
        return False
    loaded = read_after(
        page,
        "scoped_tasks",
        API + "tasks",
        link.click,
        lambda query: parse_qs(query).get("live_session_id") == [guard.target],
    )
    region = page.get_by_role("region", name="来自直播的本场筛选")
    region.wait_for()
    back = region.get_by_role("link", name="返回直播", exact=True)
    if back.get_attribute("href") != "/live/" + guard.target:
        return False
    layout = measure(page, "scoped_tasks")
    back.click()
    page.get_by_role("button", name="录制诊断", exact=True).wait_for()
    ready = player_ready(page, guard, guard.target)
    return loaded and layout and ready and urlsplit(page.url).path == "/live/" + guard.target


def empty_asr(page: Page, guard: Guard) -> bool:
    if not guard.target_verified:
        return False
    mark("empty_asr_triggered", guard.empty_ranges)
    if not guard.empty_ranges:
        mark("empty_asr_skipped", True)
        return True
    page.get_by_role("button", name="逐字稿", exact=True).click()
    panel = page.locator('[aria-label="逐字稿分片"]:visible').first
    panel.wait_for()
    toggle = page.get_by_role("switch", name="显示无文字时段", exact=True)
    mark("empty_toggle_count", toggle.count())
    if toggle.count() != 1 or toggle.get_attribute("aria-checked") != "false":
        return False
    labels = panel.get_by_text("已识别，未返回文字", exact=True)
    missing = panel.get_by_text(re.compile("转写缺失|音频缺失"))
    before = missing.count()
    if labels.count():
        return False
    toggle.press("Space")
    labels.first.wait_for(timeout=1800)
    shown = toggle.get_attribute("aria-checked") == "true" and missing.count() == before
    toggle.press("Space")
    labels.first.wait_for(state="hidden", timeout=1800)
    focused = toggle.evaluate("node=>node===document.activeElement")
    mark("empty_focus", focused)
    mark("empty_visible_changed", shown)
    return (
        shown
        and focused
        and toggle.get_attribute("aria-checked") == "false"
        and missing.count() == before
        and measure(page, "empty")
    )


def retired_filter(
    page: Page, guard: Guard, constraint: str = "state=PARTIAL_SUCCESS&focus=partial"
) -> bool:
    if not guard.target_verified:
        return False
    before, invalid = guard.pending_queries, guard.pending_mismatches
    guard.check_pending = True
    try:
        loaded = read_after(
            page,
            "legacy_link",
            API + "tasks",
            lambda: page.goto(
                ORIGIN + "/tasks?live_session_id=" + guard.target + "&" + constraint,
                wait_until="domcontentloaded",
            ),
        )
        page.get_by_role("region", name="来自直播的本场筛选").wait_for()
        layout = measure(page, "legacy_link")
        restored = (
            loaded
            and pending_scope(parse_qs(urlsplit(page.url).query), guard.target, link=True)
            and guard.pending_queries > before
            and guard.pending_mismatches == invalid
        )
    finally:
        guard.check_pending = False
    mark("legacy_scope_preserved", restored)
    return restored and layout


def published_summary(page: Page, guard: Guard) -> bool:
    if not guard.target_verified:
        return False
    mark("summary_ready", guard.summary_ready)
    if not guard.summary_ready:
        # 本次指定的是已完成的验收样本。在途、未发布不能按交付成功验收。
        return False
    page.get_by_role("button", name="总结", exact=True).click()
    page.locator('[aria-label="整场总结"]:visible article').first.wait_for()
    mark("summary_readable", guard.summary_readable)
    return guard.summary_readable and measure(page, "published_summary")


def task_filters(page: Page, guard: Guard) -> bool:
    controls = page.get_by_role("group", name="状态筛选")
    controls.wait_for()
    expand = page.get_by_role("button", name="全部统计", exact=True)
    if expand.is_visible():
        expand.click()
    stats = page.get_by_role("region", name="任务状态统计")
    stats.wait_for()
    old = sum(
        group.get_by_text(label, exact=True).count()
        for group in (controls, stats)
        for label in ("部分完成", "待核验")
    )
    count = controls.get_by_role("button").count()
    standard = count == 5 and all(
        controls.get_by_role("button", name=label, exact=True).is_visible()
        for label in ("全部", "进行中", "失败", "已完成", "已取消")
    )
    mark("main_filter_count", count)
    mark("legacy_partial_controls", old)
    controls.get_by_role("button", name="全部", exact=True).click()
    before = guard.completed_filter
    loaded = read_after(
        page,
        "completed",
        API + "tasks",
        controls.get_by_role("button", name="已完成", exact=True).click,
        lambda query: any(parse_qs(query).get(key) == ["SUCCESS"] for key in ("state", "states")),
    )
    valid = loaded and guard.completed_filter > before and guard.completed_rows_valid
    mark("success_filter_verified", valid)
    layout = measure(page, "completed")
    partial = (
        page.locator('[aria-label="任务列表"]:visible').get_by_text("部分完成", exact=True).count()
    )
    controls.get_by_role("button", name="全部", exact=True).click()
    return standard and not old and not partial and layout and valid


def separate_sample(page: Page, guard: Guard) -> bool:
    """卸载旧组件及其轮询。空文档仅提供同源环境，所有样本查询仍经过原拦截器。"""
    if guard.media.stopped or not drain_reads(page, guard):
        return False
    blank = ORIGIN + "/__finintel_smoke_idle__"

    def document(route: Route) -> None:
        request = route.request
        if (
            request.method == "GET"
            and request.url == blank
            and request.is_navigation_request()
            and request.frame == page.main_frame
        ):
            route.fulfill(
                content_type="text/html",
                body="<!doctype html><title></title>",
                headers={
                    "Content-Security-Policy": "default-src 'none'; connect-src 'self'",
                    "Cache-Control": "no-store",
                },
            )
        else:
            route.abort()
            guard.errors["failed_idle_navigation"] += 1

    page.route(blank, document, times=1)
    page.goto(blank, wait_until="domcontentloaded")
    if page.url != blank or not drain_reads(page, guard):
        return False
    if guard.media.enabled:
        # 仅在空页冷却一次，不在请求中休眠，也不重试门禁或业务请求。
        delay = 12000 if os.getloadavg()[0] >= (os.cpu_count() or 0) * 0.8 else 3000
        mark("sample_cooldown_ms", delay)
        page.wait_for_timeout(delay)
    return not guard.media.stopped


def history_id(page: Page, prefix: str, session: str = "", *, guard: Guard | None = None) -> str:
    # 只定位交接中已知的三个前缀。撞号、跨场或已隐藏时不猜测。
    if (prefix, session) not in {
        ("c72f8197", "697109fc"),
        ("3715a0df", "697109fc"),
        ("60f2c9e0", ""),
    }:
        raise ValueError
    value = page.evaluate(
        """async ([prefix,session]) => {
        const type = session ? "tasks" : "live-sessions";
        const res = await fetch("/api/v1/"+type+"?limit=3&q="+prefix,{redirect:"error"});
        if (!res.ok) throw Error();
        const data = await res.json();
        if (data.next_cursor) return "paged";
        const ids = data.items.filter(x => x.id.startsWith(prefix) && (session ?
            x.kind === "live.summary" && x.context?.live_session_id?.startsWith(session) :
            x.platform === "bilibili" && x.session_state === "CLOSED"));
        if (ids.length !== 1) return ids.length ? "ambiguous" : "missing";
        const row = ids[0];
        const binding = x => ({
            id:x.id, content_id:x.content_id, creator_id:x.creator_id, platform:x.platform,
            session_state:x.session_state, recording_state:x.recording_state, ended_at:x.ended_at
        });
        if (!session) return [row.id,binding(row)];
        // 任务仍可见不代表来源场次仍可见。只使用固定的短编号检索可见列表。
        if (!row.content_id) return "unbound";
        const live = await fetch("/api/v1/live-sessions?limit=3&q="+session,{redirect:"error"});
        if (!live.ok) throw Error();
        const list = await live.json();
        const matches = list.items.filter(x => x.id.startsWith(session));
        if (list.next_cursor) return "source_paged";
        if (matches.length !== 1 ||
            matches[0].id !== row.context.live_session_id ||
            matches[0].content_id !== row.content_id || matches[0].session_state !== "CLOSED")
            return "source_mismatch";
        return [row.id,binding(matches[0])];
    }""",
        [prefix, session],
    )
    if isinstance(value, str):
        if value in {"paged", "ambiguous", "missing", "unbound", "source_paged", "source_mismatch"}:
            mark("history_" + value, True)
        return ""
    if not value:
        return ""
    ident, row = str(UUID(value[0])), value[1]
    sid = str(UUID(row["id"]))
    if not ident.startswith(prefix) or not (sid.startswith(session) if session else sid == ident):
        return ""
    if guard is not None:
        guard.media.select(session or prefix, row)
    return ident + ("/" + sid if session else "")


def confirmed_origin(origin: Locator) -> bool:
    origin.get_by_text(re.compile("当前总结由这项任务发布|当前总结由其他任务发布")).wait_for()
    replaced = origin.get_by_text(re.compile("当前总结由其他任务发布")).is_visible()
    mark("published_replaced", replaced)
    return not replaced and origin.get_by_text("当前总结由这项任务发布。", exact=True).is_visible()


def follow_summary(page: Page, guard: Guard, sid: str, cta: Locator) -> bool:
    # 本样本已核验的场次可命中 React Query 缓存，否则必须收到点击触发的同场详情。
    if not drain_reads(page, guard):
        return False
    cached = sid in guard.releases
    mark("summary_detail_cached", cached)
    if cached:
        cta.click()
    elif not read_after(
        page, "summary_detail", API + "live-sessions/" + sid, cta.click, detail_guard=guard
    ):
        return False
    return drain_reads(page, guard)


def summary_task(page: Page, guard: Guard, chapter: bool) -> bool:
    guard.clear_reports()
    result = history_id(page, "c72f8197" if chapter else "3715a0df", "697109fc", guard=guard)
    mark("historical_task_found", bool(result))
    mark(("chapter" if chapter else "published") + "_sample_unavailable", not result)
    if not result:
        return False
    task, sid = result.split("/")
    if not read_after(
        page,
        "historical_detail",
        API + "tasks/" + task,
        lambda: page.goto(
            ORIGIN + "/tasks/" + task + "?from=live&live_session_id=" + sid,
            wait_until="domcontentloaded",
        ),
    ):
        return False
    panel = page.get_by_test_id("task-detail-page")
    panel.wait_for()
    if not drain_reads(page, guard):
        return False
    header = panel.locator("header").first
    done = header.get_by_text("已完成", exact=True).count() == 1
    mark("task_completed", done)
    ok = (
        measure(page, "historical_task")
        and done
        and not panel.get_by_text("部分完成", exact=True).count()
    )
    if chapter:
        pages = panel.get_by_text(re.compile(r"7\s*/\s*7\s*页")).count() > 0
        mark("chapter_pages", pages)
        ok &= pages and panel.get_by_text(re.compile("本地摘录")).count() > 0
    cta = panel.get_by_role("link", name="查看整场总结", exact=True)
    try:
        cta.first.wait_for()
    except BrowserTimeout:
        mark("summary_link_unavailable", True)
        raise
    mark("summary_cta_count", cta.count())
    if not cta.count():
        mark("summary_link_unavailable", True)
    if cta.count() != 1 or not cta.is_visible():
        return False
    href = urlsplit(cta.get_attribute("href") or "")
    if href.netloc or href.path != "/live/" + sid:
        return False
    ok &= cta.locator("svg").count() == 1 and not cta.locator("svg.lucide-square-play").count()
    if not follow_summary(page, guard, sid, cta):
        return False
    page.locator('[aria-label="整场总结"]:visible article').first.wait_for()
    origin = page.locator('[aria-label="来源任务"]')
    ok &= page.evaluate(
        """([sid, task]) => {
            const state = history.state?.usr;
            return state?.taskSession === sid && state.livePanel === "总结" &&
                (task ? state.taskOriginId === task : !Object.hasOwn(state, "taskOriginId"));
        }""",
        [sid, None if chapter else task],
    )
    if chapter:
        ok &= not origin.count()
    else:
        ok &= confirmed_origin(origin)
    matched = guard.report_matches(
        sid, publisher="" if chapter else task, chapter=task if chapter else ""
    )
    mark("chapter_report_verified" if chapter else "published_report_verified", matched)
    ok &= matched
    ok &= player_ready(page, guard, sid)
    return measure(page, "summary_target") and ok and urlsplit(page.url).path == "/live/" + sid


def historical_headings(page: Page, guard: Guard) -> bool:
    guard.clear_reports()
    sid = history_id(page, "60f2c9e0", guard=guard)
    mark("historical_live_found", bool(sid))
    mark("headings_sample_unavailable", not sid)
    if not sid:
        return False
    if not read_after(
        page,
        "headings_detail",
        API + "live-sessions/" + sid,
        lambda: page.goto(ORIGIN + "/live/" + sid, wait_until="domcontentloaded"),
        detail_guard=guard,
    ):
        return False
    if not drain_reads(page, guard):
        return False
    page.get_by_role("button", name="总结", exact=True).click()
    article = page.locator('[aria-label="整场总结"]:visible article').first
    article.wait_for()
    headings = article.locator("h3").filter(has_text="资金观察")
    mark("funds_headings", headings.count())
    grouped = headings.count() == 1 and headings.first.locator("..").locator("h4").count() >= 2
    matched = guard.report_matches(sid)
    mark("headings_report_verified", matched)
    ready = player_ready(page, guard, sid)
    return measure(page, "historical_summary") and grouped and matched and ready


def visit_day(page: Page, guard: Guard, day: date, name: str) -> bool:
    guard.list_day = day
    guard.scoped = guard.in_range = False
    guard.scoped_ids.clear()
    path = f"/live?from=overview&start={day}&end={day}"
    return visit(page, guard, name, path, "总览直播记录", "live-sessions")


def search_sample(page: Page, day: date) -> bool:
    return read_after(
        page,
        "live_search",
        API + "live-sessions",
        lambda: page.get_by_label("搜索直播记录", exact=True).fill(SAMPLE_TITLE),
        lambda query: day_bounds(query, day) and parse_qs(query).get("q") == [SAMPLE_TITLE],
    )


def empty_today(page: Page, guard: Guard) -> bool:
    if not search_sample(page, guard.day):
        return False
    page.get_by_text("没有匹配的直播记录", exact=True).wait_for()
    if guard.scoped_ids:
        return False
    page.get_by_role("button", name="清除筛选", exact=True).click()
    page.get_by_text("暂无直播会话", exact=True).wait_for()
    return not page.get_by_label("搜索直播记录", exact=True).input_value()


def inspect_pages(page: Page, guard: Guard) -> bool:
    guard.target_identity = None
    guard.target = ""
    guard.target_verified = False
    guard.report_stage = False
    guard.summary_ready = guard.empty_ranges = False
    guard.clear_reports()
    ok = step(
        "creators", lambda: visit(page, guard, "creators", "/creators", "博主列表", "creators")
    )
    today_ok = step("today", lambda: visit_day(page, guard, guard.day, "today"))
    ok &= today_ok
    empty = today_ok and not guard.scoped_ids
    mark("today_empty", empty)
    if empty:
        ok &= step("today_empty_search", lambda: empty_today(page, guard))
    mark("sample_is_today", guard.sample_day == guard.day)
    if guard.sample_day != guard.day:
        ok &= step("sample_day", lambda: visit_day(page, guard, guard.sample_day, "sample_day"))

    def find_closed() -> bool:
        if not search_sample(page, guard.sample_day) or not guard.target:
            return False
        row = page.locator(f'a[href="/live/{guard.target}"]:visible')
        row.first.wait_for()
        return row.count() == 1 and row.get_by_text(SAMPLE_TITLE, exact=True).is_visible()

    def detail(*, returning: bool = False) -> bool:
        if not guard.target:
            return False
        row = page.locator(f'a[href="/live/{guard.target}"]:visible')
        if returning:
            # 同一页返回可命中 React Query 的缓存。首次打开必须已核对同场详情。
            if not guard.target_verified:
                return False
            row.click()
        elif not read_after(
            page,
            "sample_detail",
            API + "live-sessions/" + guard.target,
            row.click,
            detail_guard=guard,
        ):
            return False
        page.locator(
            '[data-live-detail], button[aria-label="录制诊断"], button[aria-label="AI 处理进度"]'
        ).first.wait_for()
        page.locator(
            'button[aria-label="录制诊断"], button[aria-label="AI 处理进度"]'
        ).first.wait_for()
        ready = player_ready(page, guard, guard.target)
        return measure(page, "detail") and guard.target_verified and ready

    def panel(title: str, fields: dict[str, str]) -> bool:
        if not guard.target_verified or urlsplit(page.url).path != "/live/" + guard.target:
            return False
        try:
            trigger = page.get_by_role("button", name=title, exact=True)
            trigger.press("Enter", timeout=2300)
            dialog = page.get_by_role("dialog").last
            dialog.wait_for(timeout=1800)
            good = measure(page, next(iter(fields)) + "_dialog")
            for key, pattern in fields.items():
                seen = dialog.get_by_text(re.compile(pattern)).first.is_visible()
                mark(key + "_visible", seen)
                good &= report_check(guard.report_stage, seen) if key == "report" else seen
            if title == "AI 处理进度":
                clean = dialog.get_by_text(re.compile("部分完成")).count() == 0
                mark("processing_no_partial", clean)
                good &= clean
            page.keyboard.press("Escape")
            dialog.wait_for(state="hidden", timeout=1500)
            focused = trigger.evaluate("node=>node===document.activeElement")
            mark(next(iter(fields)) + "_focus", focused)
            return good and focused
        finally:
            if page.get_by_role("dialog").count():
                page.keyboard.press("Escape")
                page.get_by_role("dialog").last.wait_for(state="hidden", timeout=1500)

    def go_back() -> bool:
        if not guard.target or urlsplit(page.url).path != "/live/" + guard.target:
            return False
        original = guard.target
        page.go_back(wait_until="domcontentloaded")
        page.get_by_role("region", name="总览直播记录").wait_for()
        page.locator(f'a[href="/live/{original}"]:visible').wait_for()
        day = guard.sample_day.isoformat()
        url = urlsplit(page.url)
        params = parse_qs(url.query)
        returned = url.path == "/live" and all(
            params.get(key) == [value]
            for key, value in (("from", "overview"), ("start", day), ("end", day))
        )
        restored = page.get_by_label("搜索直播记录", exact=True).input_value() == SAMPLE_TITLE
        mark("back_sample_day", returned)
        mark("back_sample_search", restored)
        return measure(page, "back") and returned and restored and original == guard.target

    def refresh() -> bool:
        if urlsplit(page.url).path != "/tasks":
            return False
        ready = read_after(
            page, "refresh", API + "tasks", lambda: page.reload(wait_until="domcontentloaded")
        )
        page.locator('[aria-label="任务列表"]:visible').first.wait_for()
        return measure(page, "refresh") and ready

    found = step("closed_bilibili", find_closed)
    ok &= found
    mark("sample_unavailable", not guard.target)
    ok &= step("detail", lambda: found and detail())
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
    ok &= step("published_summary", lambda: published_summary(page, guard))
    ok &= step("empty_asr", lambda: empty_asr(page, guard))
    verified = guard.target_verified
    returned = step("back", go_back)
    ok &= returned
    if verified and returned:
        ok &= step("task_return", lambda: detail(returning=True) and live_tasks(page, guard))
    ok &= step("tasks", lambda: visit(page, guard, "tasks", "/tasks", "任务列表", "tasks"))
    ok &= step("refresh", refresh)
    ok &= step("filters", lambda: task_filters(page, guard))
    ok &= step("retired_filter", lambda: retired_filter(page, guard))
    for name, check in (
        ("chapter", lambda: summary_task(page, guard, True)),
        ("published", lambda: summary_task(page, guard, False)),
        ("headings", lambda: historical_headings(page, guard)),
    ):
        if not step(name + "_prepare", lambda: separate_sample(page, guard)):
            return False
        ok &= step(name, check)
    return ok


def drain_reads(page: Page, guard: Guard) -> bool:
    # 让 Playwright 派发剩余回调。只有连续两次空闲才关页，超时仍判失败。
    deadline = monotonic() + FETCH_MS / 1000 + 1
    quiet = 0
    while monotonic() < deadline:
        page.wait_for_timeout(75)
        quiet = 0 if guard.active_reads else quiet + 1
        if quiet == 2:
            return True
    mark("pending_at_timeout", guard.active_reads)
    guard.errors["failed_drain_timeout"] += 1
    return False


def close_context(ctx: BrowserContext, page: Page, guard: Guard) -> None:
    try:
        if not page.is_closed():
            mark("close_drained", drain_reads(page, guard))
            page.close()
        # 页面存在时绝不能移除白名单。最后等待已接管的 handler 返回，再释放请求上下文。
        if not ctx.pages:
            ctx.unroute_all(behavior="wait")
    finally:
        ctx.close()


def valid_args(args: list[str], *, terminal: bool) -> bool:
    return args == ["--preflight"] or (
        terminal
        and (
            not args
            or args
            in (
                ["--sample-day", AUTHORIZED_SAMPLE.isoformat()],
                ["--sample-day", AUTHORIZED_SAMPLE.isoformat(), PRELOAD],
            )
        )
    )


def main() -> int:
    args = sys.argv[1:]
    preflight = args == ["--preflight"]
    if (
        not valid_args(args, terminal=sys.stdin.isatty() and sys.stderr.isatty())
        or os.environ.get("CODEX_SANDBOX") == "seatbelt"
    ):
        return 2
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("error", getpass.GetPassWarning)
    for key in ("DEBUG", "PWDEBUG", "NODE_DEBUG", "SSLKEYLOGFILE", "CHROME_LOG_FILE"):
        os.environ.pop(key, None)
    preload = PRELOAD in args
    mark("local_media_preload", preload)
    if preload and not preload_ready():
        return 1
    guard = Guard(AUTHORIZED_SAMPLE if args and not preflight else None, preload=preload)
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
        ctx = None
        page = None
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
            guard.media.page = page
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
                    if width != SIZES[0][0] and not separate_sample(page, guard):
                        success = False
                        break
                    mark("width", width)
                    page.set_viewport_size({"width": width, "height": height})
                    guard.media.delivered.clear()
                    try:
                        success &= inspect_pages(page, guard)
                    except Exception:
                        mark("view_complete", False)
                        success = False
                    success &= drain_reads(page, guard)
                    if preload:
                        mark("preloaded_sessions", len(guard.media.delivered))
                        success &= len(guard.media.delivered) == 3
                        success &= measure(page, "preload_final")
                        if guard.media.stopped:
                            success = False
                            break
        finally:
            try:
                if ctx is not None and page is not None:
                    close_context(ctx, page, guard)
            finally:
                browser.close()
            mark("media_requests", guard.media.count)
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
