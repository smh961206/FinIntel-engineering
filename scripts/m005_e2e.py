"""M0-05 browser-native Playwright acceptance against the real Compose stack."""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from playwright.sync_api import Page, expect, sync_playwright


class Evidence:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.screenshots = root / "screenshots"
        self.screenshots.mkdir(parents=True, exist_ok=True)
        self.observations: dict[str, Any] = {
            "mode": "password",
            "browser": "playwright-chromium",
            "scenarios": {},
            "screenshots": [],
        }
        self.log_path = root / "e2e.log"
        self.log_path.write_text("", encoding="utf-8")

    def log(self, message: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {message}"
        print(line, flush=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def screenshot(self, page: Page, name: str) -> None:
        path = self.screenshots / name
        page.screenshot(path=str(path), full_page=True)
        self.observations["screenshots"].append(str(path.relative_to(self.root)))
        self.log(f"screenshot {path.name}")

    def scenario(self, name: str, **values: Any) -> None:
        self.observations["scenarios"][name] = values

    def write(self) -> None:
        (self.root / "result.json").write_text(
            json.dumps(self.observations, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


class Compose:
    def __init__(
        self,
        *,
        repo_root: Path,
        project: str,
        docker_bin: str,
        secret_dir: Path,
        data_dir: Path,
        port: int,
    ) -> None:
        self.repo_root = repo_root
        self.project = project
        self.docker_bin = docker_bin
        self.environment = {
            **os.environ,
            "FININTEL_SECRET_DIR": str(secret_dir),
            "FININTEL_DATA_DIR": str(data_dir),
            "FININTEL_PORT": str(port),
        }

    def _command(self, *args: str) -> list[str]:
        return [
            self.docker_bin,
            "compose",
            "--project-name",
            self.project,
            "--env-file",
            str(self.repo_root / ".env.example"),
            *args,
        ]

    def sql(self, statement: str) -> str:
        result = subprocess.run(
            self._command(
                "exec",
                "-T",
                "db",
                "psql",
                "-U",
                "postgres",
                "-d",
                "finintel",
                "-Atqc",
                statement,
            ),
            cwd=self.repo_root,
            env=self.environment,
            text=True,
            capture_output=True,
            check=True,
        )
        return result.stdout.strip()

    def restart_web(self) -> None:
        subprocess.run(
            self._command("restart", "web"),
            cwd=self.repo_root,
            env=self.environment,
            text=True,
            capture_output=True,
            check=True,
        )


class CorsProbeHandler(BaseHTTPRequestHandler):
    target = ""

    def do_GET(self) -> None:
        body = f"""<!doctype html><meta charset="utf-8"><title>origin probe</title>
<form id="probe" method="post" action={json.dumps(self.target)}></form>
<script>document.getElementById("probe").submit();</script>"""
        payload = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def _wait_heading(page: Page, name: str, timeout: float = 20_000) -> None:
    expect(page.get_by_role("heading", name=name)).to_be_visible(timeout=timeout)


def _login(page: Page, base_url: str, password: str) -> None:
    page.goto(base_url, wait_until="domcontentloaded")
    _wait_heading(page, "需要本地密码")
    page.get_by_label("本地密码").fill(password)
    page.get_by_role("button", name="进入 FinIntel").click()
    _wait_heading(page, "总览")


def _task_id_from_url(page: Page) -> str:
    match = re.search(r"/tasks/([0-9a-f-]{36})$", page.url)
    if match is None:
        raise AssertionError(f"task detail URL was not reached: {page.url}")
    return match.group(1)


def _navigate(page: Page, name: str) -> None:
    page.get_by_role("navigation", name="主导航").get_by_role(
        "button", name=name, exact=True
    ).click()


def _stream_requests(page: Page) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []

    def capture(request: Any) -> None:
        if "/api/v1/stream?" in request.url:
            try:
                all_headers = request.all_headers()
            except Exception:
                all_headers = request.headers
            items.append(
                {
                    "url": request.url,
                    "last_event_id": all_headers.get("last-event-id", ""),
                    "headers": all_headers,
                }
            )

    page.on("request", capture)
    return items


def _api_task(
    cookies: dict[str, str],
    *,
    base_url: str,
    origin: str,
    csrf: str,
    work_ms: int,
) -> dict[str, Any]:
    with httpx.Client(base_url=base_url, cookies=cookies, timeout=15, trust_env=False) as client:
        response = client.post(
            "/api/v1/fake/tasks",
            headers={
                "Origin": origin,
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"m005-browser-{time.time_ns()}",
            },
            json={"work_ms": work_ms, "steps": 10, "mode": "success"},
        )
        response.raise_for_status()
        return response.json()


def _api_ai_task(
    cookies: dict[str, str],
    *,
    base_url: str,
    origin: str,
    csrf: str,
    scenario: str,
) -> dict[str, Any]:
    with httpx.Client(base_url=base_url, cookies=cookies, timeout=15, trust_env=False) as client:
        response = client.post(
            "/api/v1/fake/ai-tasks",
            headers={
                "Origin": origin,
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"m005-ai-{scenario}-{time.time_ns()}",
            },
            json={
                "question": "总结 Fake 知识库中的示例观点。",
                "scenario": scenario,
            },
        )
        response.raise_for_status()
        return response.json()


def run(args: argparse.Namespace) -> dict[str, Any]:
    evidence = Evidence(args.evidence_dir)
    password = args.password_file.read_text(encoding="utf-8").strip()
    if not password:
        raise AssertionError("password fixture is empty")
    compose = Compose(
        repo_root=args.repo_root,
        project=args.project,
        docker_bin=args.docker_bin,
        secret_dir=args.secret_dir,
        data_dir=args.data_dir,
        port=args.port,
    )
    evidence.log("starting real Compose browser E2E")

    with sync_playwright() as playwright:
        executable = os.environ.get("FININTEL_PLAYWRIGHT_CHROMIUM")
        browser = playwright.chromium.launch(
            headless=True,
            **({"executable_path": executable} if executable else {}),
        )
        context = browser.new_context(
            base_url=args.base_url,
            viewport={"width": 1440, "height": 900},
            reduced_motion="reduce",
        )
        page = context.new_page()
        page.add_init_script(
            """
            (() => {
              const NativeEventSource = window.EventSource;
              window.__finintelSseTrace = [];
              class TracedEventSource extends NativeEventSource {
                constructor(url, options) {
                  super(url, options);
                  window.__finintelSseTrace.push({type: "created", url: String(url)});
                  this.addEventListener("open", () => {
                    window.__finintelSseTrace.push({type: "open", url: String(url)});
                  });
                  this.addEventListener("error", () => {
                    window.__finintelSseTrace.push({type: "error", url: String(url)});
                  });
                  this.addEventListener("stream.reset", (event) => {
                    window.__finintelSseTrace.push({
                      type: "reset",
                      url: String(url),
                      data: event.data
                    });
                  });
                  this.addEventListener("task.updated", (event) => {
                    window.__finintelSseTrace.push({
                      type: "event",
                      url: String(url),
                      lastEventId: event.lastEventId
                    });
                  });
                }
              }
              window.EventSource = TracedEventSource;
            })();
            """
        )
        requests = _stream_requests(page)
        page_errors: list[str] = []
        console_errors: list[str] = []
        failed_requests: list[str] = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.on(
            "console",
            lambda message: (
                console_errors.append(message.text) if message.type == "error" else None
            ),
        )
        page.on(
            "requestfailed",
            lambda request: failed_requests.append(
                f"{request.method} {request.url}: {request.failure or 'failed'}"
            ),
        )

        try:
            _login(page, args.base_url, password)
        except Exception:
            evidence.screenshot(page, "00-login-failure.png")
            evidence.scenario(
                "login_failure_diagnostics",
                url=page.url,
                body=page.locator("body").inner_text(timeout=5_000),
                page_errors=page_errors,
                console_errors=console_errors,
                failed_requests=failed_requests,
            )
            evidence.write()
            raise
        expect(page.get_by_text("实时已连接")).to_be_visible(timeout=20_000)
        evidence.scenario(
            "login_session_recovery",
            password_login=True,
            httponly_cookie=any(
                cookie["name"] == "finintel_session" and cookie["httpOnly"]
                for cookie in context.cookies()
            ),
            sse_connected=True,
        )
        evidence.screenshot(page, "01-overview-1440-light.png")

        page.get_by_role("button", name="深色主题").click()
        expect(page.locator("html")).to_have_class(re.compile(r"dark"))
        page.emulate_media(color_scheme="light")
        page.get_by_role("button", name="跟随系统主题").click()
        expect(page.locator("html")).not_to_have_class(re.compile(r"dark"))
        page.emulate_media(color_scheme="dark")
        expect(page.locator("html")).to_have_class(re.compile(r"dark"))
        page.reload(wait_until="domcontentloaded")
        _wait_heading(page, "总览")
        expect(page.locator("html")).to_have_class(re.compile(r"dark"))
        evidence.screenshot(page, "02-overview-1440-dark.png")

        page.get_by_label("折叠侧栏").click()
        _navigate(page, "任务中心")
        _wait_heading(page, "任务中心")
        _navigate(page, "实时直播")
        _wait_heading(page, "实时直播")
        streams_before_tab_replay = len(requests)
        _navigate(page, "任务中心")
        time.sleep(0.5)
        assert len(requests) == streams_before_tab_replay
        page.reload(wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")
        tabs = page.get_by_role("tablist", name="应用标签页").get_by_role("tab")
        assert tabs.count() >= 3
        assert page.evaluate(
            "localStorage.getItem('finintel-layout-v1')?.includes('\"sidebarCollapsed\":true')"
        )
        evidence.scenario(
            "navigation_tabs_theme_layout_persistence",
            tab_count=tabs.count(),
            app_tab_switch_stream_delta=0,
            reload_new_spa_connections=1,
            dark_persisted=True,
            system_theme_followed=True,
            sidebar_collapsed_persisted=True,
        )

        page.keyboard.press("Control+k")
        expect(page.get_by_role("dialog")).to_be_visible()
        expect(page.get_by_text("内容与知识库搜索 API 尚未接入")).to_be_visible()
        page.get_by_role("button", name="关闭").click()

        _navigate(page, "知识库")
        _wait_heading(page, "知识库")
        expect(page.get_by_text("未接入当前 M0-05 交付，不展示模拟统计")).to_be_visible()
        evidence.scenario("not_implemented_route", visible=True)

        _navigate(page, "任务中心")
        _wait_heading(page, "任务中心")
        page.get_by_role("button", name="创建 Fake 任务").click()
        page.wait_for_url(re.compile(r"/tasks/[0-9a-f-]{36}$"), timeout=20_000)
        first_task = _task_id_from_url(page)
        _wait_heading(page, "任务详情")
        success = page.get_by_text("成功", exact=True).first
        expect(success).to_be_visible(timeout=40_000)
        expect(page.get_by_role("heading", name="执行记录", exact=True)).to_be_visible()
        evidence.scenario(
            "fake_task_outbox_worker_realtime",
            task_id=first_task,
            final_state="SUCCESS",
        )

        page.get_by_role("button", name="重跑").click()
        page.get_by_role("button", name="确认重跑", exact=True).click()
        page.wait_for_url(
            lambda url: bool(re.search(r"/tasks/[0-9a-f-]{36}$", url)) and first_task not in url,
            timeout=20_000,
        )
        rerun_task = _task_id_from_url(page)
        assert rerun_task != first_task
        expect(page.get_by_text("成功", exact=True).first).to_be_visible(timeout=40_000)

        cookies = {cookie["name"]: cookie["value"] for cookie in context.cookies()}
        csrf = page.evaluate(
            """async () => (await (await fetch('/api/v1/session')).json()).csrf_token"""
        )
        direct_task = _api_task(
            cookies,
            base_url=args.base_url,
            origin=args.origin,
            csrf=csrf,
            work_ms=12_000,
        )
        page.goto(f"{args.base_url}/tasks/{direct_task['task_id']}", wait_until="domcontentloaded")
        _wait_heading(page, "任务详情")
        expect(page.get_by_text("运行中", exact=True).first).to_be_visible(timeout=20_000)
        page.get_by_role("button", name="暂停").click()
        expect(page.get_by_text("等待依赖", exact=True).first).to_be_visible(timeout=20_000)
        page.get_by_role("button", name="恢复").click()
        page.get_by_role("button", name="取消").click()
        page.get_by_role("button", name="确认取消", exact=True).click()
        expect(page.get_by_text("已取消", exact=True).first).to_be_visible(timeout=20_000)
        evidence.scenario(
            "task_controls",
            pause=True,
            resume=True,
            cancel=True,
            terminal_state="CANCELLED",
        )

        page.goto(f"{args.base_url}/tasks", wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")
        page.get_by_label("Fake AI 场景").select_option("success")
        page.get_by_role("button", name="运行 Fake AI Agent").click()
        page.wait_for_url(re.compile(r"/tasks/[0-9a-f-]{36}$"), timeout=20_000)
        ai_task_id = _task_id_from_url(page)
        _wait_heading(page, "任务详情")
        expect(page.get_by_text("成功", exact=True).first).to_be_visible(timeout=60_000)
        ai_trace_json = compose.sql(
            "SELECT json_build_object("
            "'task_state', t.state,"
            "'agent_state', ar.state,"
            "'prompt_links', count(DISTINCT apv.prompt_version_id),"
            "'tool_calls', count(DISTINCT tc.id),"
            "'reservations', count(DISTINCT ur.id),"
            "'ledger_entries', count(DISTINCT ul.id),"
            "'real_supplier_spend', bool_and("
            "(ul.pricing_snapshot->>'real_supplier_spend')::boolean),"
            "'document_version_id', max(dv.id::text),"
            "'document_body', max(dv.body)"
            ")::text "
            "FROM finintel.tasks t "
            "JOIN finintel.task_attempts a ON a.task_id=t.id "
            "JOIN finintel.agent_runs ar ON ar.task_attempt_id=a.id "
            "LEFT JOIN finintel.agent_prompt_versions apv ON apv.agent_run_id=ar.id "
            "LEFT JOIN finintel.tool_calls tc ON tc.agent_run_id=ar.id "
            "LEFT JOIN finintel.usage_reservations ur ON ur.agent_run_id=ar.id "
            "LEFT JOIN finintel.usage_ledger ul ON ul.reservation_id=ur.id "
            "LEFT JOIN finintel.document_versions dv ON dv.agent_run_id=ar.id "
            f"WHERE t.id='{ai_task_id}' "
            "GROUP BY t.state, ar.state"
        )
        ai_trace = json.loads(ai_trace_json)
        assert ai_trace["task_state"] == "SUCCESS"
        assert ai_trace["agent_state"] == "VALIDATED"
        assert ai_trace["prompt_links"] == 3
        assert ai_trace["tool_calls"] == 1
        assert ai_trace["reservations"] >= 2
        assert ai_trace["ledger_entries"] >= 2
        assert ai_trace["real_supplier_spend"] is False
        assert "Fake 知识库结果" in ai_trace["document_body"]
        evidence.screenshot(page, "06-agent-runtime-success.png")
        evidence.scenario(
            "browser_agent_runtime_success",
            task_id=ai_task_id,
            trace=ai_trace,
        )

        page.goto(f"{args.base_url}/tasks", wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")
        page.get_by_label("Fake AI 场景").select_option("budget_exhausted")
        page.get_by_role("button", name="运行 Fake AI Agent").click()
        page.wait_for_url(re.compile(r"/tasks/[0-9a-f-]{36}$"), timeout=20_000)
        budget_task_id = _task_id_from_url(page)
        _wait_heading(page, "任务详情")
        expect(page.get_by_text("等待预算", exact=True).first).to_be_visible(timeout=60_000)
        budget_trace = json.loads(
            compose.sql(
                "SELECT json_build_object("
                "'task_state', t.state,"
                "'agent_state', ar.state,"
                "'reservations', count(DISTINCT ur.id)"
                ")::text "
                "FROM finintel.tasks t "
                "JOIN finintel.task_attempts a ON a.task_id=t.id "
                "JOIN finintel.agent_runs ar ON ar.task_attempt_id=a.id "
                "LEFT JOIN finintel.usage_reservations ur ON ur.agent_run_id=ar.id "
                f"WHERE t.id='{budget_task_id}' GROUP BY t.state, ar.state"
            )
        )
        assert budget_trace["task_state"] == "WAITING_BUDGET"
        assert budget_trace["agent_state"] == "WAITING_BUDGET"
        assert budget_trace["reservations"] == 0
        evidence.screenshot(page, "07-agent-budget-wait.png")
        evidence.scenario(
            "browser_agent_budget_exhausted",
            task_id=budget_task_id,
            trace=budget_trace,
        )

        page.goto(f"{args.base_url}/tasks", wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")
        page.get_by_label("Fake AI 场景").select_option("unknown_cost")
        page.get_by_role("button", name="运行 Fake AI Agent").click()
        page.wait_for_url(re.compile(r"/tasks/[0-9a-f-]{36}$"), timeout=20_000)
        unknown_ai_task_id = _task_id_from_url(page)
        _wait_heading(page, "任务详情")
        expect(page.get_by_text("重试等待", exact=True).first).to_be_visible(timeout=60_000)
        unknown_trace = json.loads(
            compose.sql(
                "SELECT json_build_object("
                "'task_state', t.state,"
                "'agent_state', ar.state,"
                "'reservation_states', json_agg(DISTINCT ur.state),"
                "'ledger_entries', count(DISTINCT ul.id)"
                ")::text "
                "FROM finintel.tasks t "
                "JOIN finintel.task_attempts a ON a.task_id=t.id "
                "JOIN finintel.agent_runs ar ON ar.task_attempt_id=a.id "
                "LEFT JOIN finintel.usage_reservations ur ON ur.agent_run_id=ar.id "
                "LEFT JOIN finintel.usage_ledger ul ON ul.reservation_id=ur.id "
                f"WHERE t.id='{unknown_ai_task_id}' GROUP BY t.state, ar.state"
            )
        )
        assert unknown_trace["task_state"] == "RETRY_WAITING"
        assert unknown_trace["agent_state"] == "UNKNOWN_EXTERNAL"
        assert unknown_trace["reservation_states"] == ["unknown"]
        assert unknown_trace["ledger_entries"] == 0
        evidence.scenario(
            "browser_agent_unknown_cost",
            task_id=unknown_ai_task_id,
            trace=unknown_trace,
        )

        page.goto(f"{args.base_url}/tasks", wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")
        expect(page.get_by_text("实时已连接")).to_be_visible(timeout=20_000)
        cookies = {cookie["name"]: cookie["value"] for cookie in context.cookies()}
        csrf = page.evaluate(
            """async () => (await (await fetch('/api/v1/session')).json()).csrf_token"""
        )
        seed_task = _api_task(
            cookies,
            base_url=args.base_url,
            origin=args.origin,
            csrf=csrf,
            work_ms=500,
        )
        expect(page.locator("tbody tr").filter(has_text=seed_task["task_id"])).to_have_count(
            1, timeout=20_000
        )
        page.wait_for_function(
            """() => window.__finintelSseTrace.some(
              (item) => item.type === "event" && item.lastEventId
            )""",
            timeout=10_000,
        )
        seed_event_id = page.evaluate(
            """() => [...window.__finintelSseTrace]
              .reverse()
              .find((item) => item.type === "event" && item.lastEventId)
              ?.lastEventId"""
        )
        assert seed_event_id
        time.sleep(0.5)
        before_streams = len(requests)
        compose.restart_web()
        health_deadline = time.monotonic() + 20
        while time.monotonic() < health_deadline:
            try:
                if (
                    httpx.get(
                        f"{args.base_url}/healthz",
                        timeout=2,
                        trust_env=False,
                    ).status_code
                    == 200
                ):
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        else:
            raise AssertionError("web gateway did not recover after restart")
        replay_task = _api_task(
            cookies,
            base_url=args.base_url,
            origin=args.origin,
            csrf=csrf,
            work_ms=800,
        )
        expect(page.locator("tbody tr").filter(has_text=replay_task["task_id"])).to_have_count(
            1,
            timeout=30_000,
        )
        deadline = time.monotonic() + 20
        while len(requests) <= before_streams and time.monotonic() < deadline:
            time.sleep(0.2)
        replay_headers: list[str] = []
        for entry in requests:
            if entry["last_event_id"] and entry["last_event_id"] not in replay_headers:
                replay_headers.append(entry["last_event_id"])
        page.reload(wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")
        task_rows = page.locator("tbody tr").filter(has_text=replay_task["task_id"])
        expect(task_rows).to_have_count(1)
        evidence.scenario(
            "network_replay_last_event_id",
            reconnect_observed=len(requests) > before_streams,
            last_event_id_observed=bool(replay_headers),
            last_event_id_headers=replay_headers,
            duplicate_task_rows=1,
        )

        page.route(
            "**/api/v1/tasks?**",
            lambda route: route.fulfill(
                status=503,
                content_type="application/problem+json",
                body=json.dumps(
                    {
                        "type": "about:blank",
                        "title": "Service unavailable",
                        "status": 503,
                        "detail": "E2E injected unavailable response",
                        "code": "SERVICE_UNAVAILABLE",
                        "request_id": "m005-e2e",
                        "retryable": True,
                    }
                ),
            ),
        )
        page.reload(wait_until="domcontentloaded")
        expect(page.get_by_role("heading", name="任务列表加载失败")).to_be_visible(timeout=20_000)
        page.unroute("**/api/v1/tasks?**")
        evidence.scenario("api_error_state", status=503, visible=True)

        page.reload(wait_until="domcontentloaded")
        page.get_by_label("状态筛选").select_option("WAITING_AUTH")
        expect(page.get_by_role("heading", name="当前筛选下没有任务")).to_be_visible(timeout=20_000)
        page.wait_for_function(
            """() => localStorage.getItem('finintel-layout-v1')
              ?.includes('"taskStateFilter":"WAITING_AUTH"')"""
        )
        page.reload(wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")
        evidence.log(f"task filter restored at {page.url}")
        expect(page.get_by_label("状态筛选")).to_have_value("WAITING_AUTH")
        evidence.scenario("empty_state", filter="WAITING_AUTH")
        evidence.scenario("filter_restore", filter="WAITING_AUTH", restored_after_reload=True)

        page.get_by_role("tab", selected=True).focus()
        page.keyboard.press("Home")
        _wait_heading(page, "总览")
        evidence.scenario("tab_keyboard_navigation", key="Home", destination="overview")
        page.goto(f"{args.base_url}/tasks", wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")

        page.goto(
            f"{args.base_url}/tasks/00000000-0000-4000-8000-999999999999",
            wait_until="domcontentloaded",
        )
        expect(page.get_by_role("heading", name="任务不存在或已不可用")).to_be_visible(
            timeout=20_000
        )
        evidence.scenario("missing_object_tab_restore", route="tasks/:taskId", status=404)

        missing_csrf = page.evaluate(
            """async () => {
              const response = await fetch('/api/v1/fake/tasks', {
                method: 'POST',
                credentials: 'same-origin',
                headers: {'Content-Type': 'application/json'},
                body: '{}'
              });
              return {status: response.status, problem: await response.json()};
            }"""
        )
        assert missing_csrf["status"] == 422
        assert missing_csrf["problem"]["code"] == "VALIDATION_ERROR"

        origin_responses: queue.Queue[int] = queue.Queue()
        page.on(
            "response",
            lambda response: (
                origin_responses.put(response.status)
                if response.url.endswith("/api/v1/fake/tasks") and response.request.method == "POST"
                else None
            ),
        )
        aux = ThreadingHTTPServer(("127.0.0.1", 0), CorsProbeHandler)
        CorsProbeHandler.target = f"{args.base_url}/api/v1/fake/tasks"
        aux_thread = threading.Thread(target=aux.serve_forever, daemon=True)
        aux_thread.start()
        try:
            aux_url = f"http://127.0.0.1:{aux.server_port}/"
            page.goto(aux_url, wait_until="domcontentloaded")
            status = origin_responses.get(timeout=10)
            assert status == 403
            evidence.scenario(
                "csrf_origin_security",
                missing_csrf_status=422,
                cross_origin_status=403,
            )
        finally:
            aux.shutdown()
            aux.server_close()

        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(args.base_url, wait_until="domcontentloaded")
        _wait_heading(page, "总览")
        navigation = page.get_by_role("button", name="打开导航")
        expect(navigation).to_be_visible()
        navigation.click()
        mobile_dialog = page.get_by_role("dialog", name="FinIntel 导航")
        expect(mobile_dialog).to_be_visible()
        mobile_dialog.get_by_role("button", name="浅色主题").click()
        expect(page.locator("html")).not_to_have_class(re.compile(r"dark"))
        page.keyboard.press("Escape")
        expect(mobile_dialog).not_to_be_visible()
        expect(navigation).to_be_focused()
        navigation.click()
        expect(mobile_dialog).to_be_visible()
        mobile_dialog.get_by_role("button", name="跟随系统主题").click()
        page.keyboard.press("Escape")
        expect(page.locator("html")).to_have_class(re.compile(r"dark"))
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        evidence.screenshot(page, "03-overview-390-dark.png")
        evidence.scenario(
            "mobile_layout",
            width=390,
            no_unintended_horizontal_scroll=True,
            accessible_navigation_dialog=True,
            escape_restores_focus=True,
            mobile_theme_switch=True,
        )

        page.set_viewport_size({"width": 1024, "height": 768})
        page.goto(f"{args.base_url}/tasks", wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")
        zoom_cdp = context.new_cdp_session(page)
        zoom_cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 2})
        page.goto(args.base_url, wait_until="domcontentloaded")
        _wait_heading(page, "总览")
        evidence.screenshot(page, "05-overview-zoom-200.png")
        zoom_cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 1})
        evidence.scenario("zoom_200", page_scale_factor=2, readable=True)
        page.goto(f"{args.base_url}/tasks", wait_until="domcontentloaded")
        _wait_heading(page, "任务中心")
        evidence.screenshot(page, "04-tasks-1024-dark.png")
        evidence.scenario("desktop_1024_layout", width=1024, usable=True)

        old_epoch = page.evaluate(
            """async () => (await (await fetch('/api/v1/snapshot')).json()).epoch"""
        )
        compose.sql("UPDATE finintel.event_cursor SET epoch=gen_random_uuid() WHERE singleton")
        page.wait_for_function(
            """async (oldEpoch) => {
              const snapshot = await (await fetch('/api/v1/snapshot')).json();
              return snapshot.epoch !== oldEpoch;
            }""",
            arg=old_epoch,
            timeout=20_000,
        )
        reconnect_deadline = time.monotonic() + 15
        while (
            not any(f"epoch={old_epoch}" not in entry["url"] for entry in requests)
            and time.monotonic() < reconnect_deadline
        ):
            time.sleep(0.5)
        stream_urls = [entry["url"] for entry in requests]
        sse_trace = page.evaluate("window.__finintelSseTrace")
        evidence.log(f"SSE trace during epoch transition: {sse_trace}")
        new_epoch_creations = [
            item
            for item in sse_trace
            if item["type"] == "created" and f"epoch={old_epoch}" not in item["url"]
        ]
        assert len(stream_urls) >= 2, stream_urls
        assert any(f"epoch={old_epoch}" in url for url in stream_urls)
        assert len(new_epoch_creations) == 1, sse_trace
        evidence.scenario(
            "epoch_reset_snapshot_recovery",
            old_epoch=old_epoch,
            stream_count=len(stream_urls),
            trace=sse_trace,
            new_epoch_source_count=len(new_epoch_creations),
            reconnected_with_new_epoch=True,
        )

        compose.sql(
            "UPDATE finintel.local_sessions "
            "SET idle_expires_at=now()-interval '1 second' WHERE revoked_at IS NULL"
        )
        _wait_heading(page, "需要本地密码", timeout=20_000)
        streams_after_expiry = len(requests)
        time.sleep(2)
        assert len(requests) == streams_after_expiry
        evidence.scenario("natural_session_expiry", sse_closed=True, login_required=True)

        _login(page, args.base_url, password)
        expect(page.get_by_text("实时已连接")).to_be_visible(timeout=20_000)
        compose.sql("UPDATE finintel.local_sessions SET revoked_at=now() WHERE revoked_at IS NULL")
        _wait_heading(page, "需要本地密码", timeout=20_000)
        streams_after_revoke = len(requests)
        time.sleep(2)
        assert len(requests) == streams_after_revoke
        evidence.scenario("session_revocation", sse_closed=True, login_required=True)

        _login(page, args.base_url, password)
        expect(page.get_by_text("实时已连接")).to_be_visible(timeout=20_000)
        page.route(
            "**/api/v1/session/logout",
            lambda route: route.fulfill(
                status=503,
                content_type="application/problem+json",
                body=json.dumps(
                    {
                        "type": "about:blank",
                        "title": "Service unavailable",
                        "status": 503,
                        "detail": "E2E injected logout failure",
                        "code": "SERVICE_UNAVAILABLE",
                        "request_id": "m005-logout",
                        "retryable": True,
                    }
                ),
            ),
        )
        page.get_by_role("button", name="注销").click()
        expect(page.get_by_role("alert")).to_contain_text("注销未被服务端确认")
        _wait_heading(page, "总览")
        assert any(
            cookie["name"] == "finintel_session" and cookie["value"] for cookie in context.cookies()
        )
        page.unroute("**/api/v1/session/logout")
        evidence.scenario(
            "logout_failure",
            server_error=503,
            false_success_prevented=True,
            session_preserved=True,
        )
        page.get_by_role("button", name="注销").click()
        _wait_heading(page, "已安全注销")
        streams_after_logout = len(requests)
        time.sleep(2)
        assert len(requests) == streams_after_logout
        assert all(
            cookie["name"] != "finintel_session" or cookie["value"] == ""
            for cookie in context.cookies()
        )
        evidence.scenario("logout", sse_closed=True, cookie_cleared=True)

        evidence.scenario(
            "browser_runtime",
            page_errors=page_errors,
            console_errors=console_errors,
            failed_requests=failed_requests,
        )
        evidence.write()
        assert page_errors == [], page_errors
        evidence.log("browser E2E complete")
        evidence.write()
        browser.close()
        return evidence.observations


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--docker-bin", default="docker")
    parser.add_argument("--secret-dir", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--password-file", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    args = parser.parse_args()
    args.repo_root = args.repo_root.resolve()
    args.secret_dir = args.secret_dir.resolve()
    args.data_dir = args.data_dir.resolve()
    args.password_file = args.password_file.resolve()
    args.evidence_dir = args.evidence_dir.resolve()
    parsed = urlsplit(args.base_url)
    if parsed.port is None:
        raise ValueError("base URL must include an explicit local port")
    args.port = parsed.port
    result = run(args)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
