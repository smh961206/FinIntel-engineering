"""M1-09 / UI-029。只用合成路由和给定静态包，绝不连接本机业务服务。"""

import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from playwright.sync_api import Browser, Locator, Page, Route, expect, sync_playwright

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from browser_preflight import require_local_browser  # noqa: E402
from config_status import CONFIG_STATUS_API  # noqa: E402
from test_notifications_browser import ORIGIN, check_bell  # noqa: E402

NOTICES = "/api/v1/notifications"
BATCH = NOTICES + "/read-batches"
BILL = "10000000-0000-4000-8000-000000000099"
Row = dict[str, Any]


def notice(number: int) -> Row:
    stamp = (datetime.now(UTC) - timedelta(minutes=number)).isoformat()
    resolved = number > 12
    return {
        "id": str(UUID(int=number + 1)),
        "title": f"合成提醒 {number:02d}",
        "body": "费用待核对" if number == 1 else "合成巡检记录",
        "reason": "BILLING_UNKNOWN" if number == 1 else "AUTH_VERIFY",
        "target": "billing" if number == 1 else "auth",
        "reservation_id": BILL if number == 1 else None,
        "object_id": None,
        "platform": "douyin",
        "severity": "critical" if number == 1 else "warning",
        "created_at": stamp,
        "last_seen_at": stamp,
        "occurrences": 1,
        "resolved_at": stamp if resolved else None,
        "resolution": "已恢复" if resolved else None,
        "revision": number + 1,
        "read_at": stamp if number == 2 else None,
    }


class Notices:
    """小型有状态替身，精确记录请求顺序。禁止自动回退至真实 API。"""

    def __init__(self, csrf: str) -> None:
        self.csrf = csrf
        self.rows = [notice(n) for n in range(1, 17)]
        self.calls: list[str] = []
        self.keys: list[str] = []
        self.batches: dict[str, tuple[Row, dict[str, int], Row]] = {}
        self.visible: set[str] = set()
        self.scope = ""
        self.fault = ""
        self.failed: list[str] = []
        self.queries: list[tuple[str, int]] = []

    def filtered(self, scope: str) -> list[Row]:
        assert scope in ("all", "active", "resolved", "unread")
        return [
            r
            for r in self.rows
            if scope == "all"
            or (scope == "unread" and not r["read_at"])
            or (scope == "active" and not r["resolved_at"])
            or (scope == "resolved" and r["resolved_at"])
        ]

    def health(self) -> Row:
        active = self.filtered("active")
        return {
            "active": len(active),
            "critical": sum(r["severity"] == "critical" for r in active),
            "unread": len(self.filtered("unread")),
            "status": "attention",
            "checked_at": datetime.now(UTC).isoformat(),
        }

    def listing(self, query: str) -> Row:
        params = parse_qs(query, keep_blank_values=True)
        assert params.keys() <= {"filter", "limit", "cursor"}
        assert params["limit"] == ["10"]
        assert all(len(v) == 1 for v in params.values())
        scope = params["filter"][0]
        rows = self.filtered(scope)
        start = 0
        if "cursor" in params:
            assert params["cursor"] == [scope + "-next"]
            start = 10
        self.queries.append((scope, start))
        page = rows[start : start + 10]
        self.visible = {r["id"] for r in page}
        self.scope = scope
        return {
            "items": page,
            "total": len(rows),
            "next_cursor": scope + "-next" if len(rows) > start + 10 else None,
        }

    def command(self, method: str, path: str, headers: dict[str, str], body: Row | None) -> Row:
        key = headers["idempotency-key"]
        assert 0 < len(key) <= 128
        self.keys.append(key)
        if method == "GET":
            assert path == BATCH + "/receipt"
            assert body is None
            assert "x-csrf-token" not in headers
            self.calls.append("receipt")
            return self.batches[key][2]
        assert method == "POST"
        assert self.csrf
        assert headers["x-csrf-token"] == self.csrf
        if path == BATCH + "/prepare":
            self.calls.append("prepare")
            assert body
            assert body["filter"] == self.scope
            if key in self.batches:
                assert self.batches[key][0] == body
                return self.batches[key][2]
            candidates = self.filtered(self.scope)
            if body["mode"] == "all":
                assert set(body) == {"mode", "filter"}
                versions = {r["id"]: r["revision"] for r in candidates if not r["read_at"]}
            else:
                assert body["mode"] == "selected"
                assert set(body) == {"mode", "filter", "items"}
                items = body["items"]
                versions = {i["id"]: i["revision"] for i in items}
                assert 0 < len(versions) == len(items) <= 100
                assert all(
                    set(i) == {"id", "revision"} and type(i["revision"]) is int for i in items
                )
                assert versions.keys() <= self.visible
                assert versions == {
                    r["id"]: r["revision"]
                    for r in candidates
                    if r["id"] in versions and not r["read_at"]
                }
            receipt = {
                "batch_id": str(UUID(int=1000 + len(self.batches))),
                "mode": body["mode"],
                "filter": self.scope,
                "status": "prepared",
                "total": len(versions),
                "updated": 0,
                "already_read": 0,
                "skipped_ids": [],
                "expires_at": (
                    datetime.now(UTC)
                    + (timedelta(seconds=3) if self.fault == "short_lived" else timedelta(days=7))
                ).isoformat(),
            }
            self.batches[key] = (body, versions, receipt)
            return receipt
        self.calls.append("apply")
        _, versions, receipt = self.batches[key]
        assert path == f"{BATCH}/{receipt['batch_id']}/apply"
        assert body is None
        if receipt["status"] == "applied":
            return receipt
        assert datetime.fromisoformat(receipt["expires_at"]) > datetime.now(UTC)
        current = {r["id"]: r for r in self.filtered(receipt["filter"])}
        for identifier, revision in versions.items():
            row = current.get(identifier)
            if row is None or row["revision"] != revision:
                receipt["skipped_ids"].append(identifier)
            elif row["read_at"]:
                receipt["already_read"] += 1
            else:
                row.update(read_at=datetime.now(UTC).isoformat(), revision=revision + 1)
                receipt["updated"] += 1
        receipt["status"] = "applied"
        return receipt

    def during_confirmation(self, key: str) -> None:
        # 只在已冻结且尚未确认的窗口制造两种并发变化。不能等到 apply 才造数据。
        _, versions, receipt = self.batches[key]
        assert receipt["status"] == "prepared"
        assert self.calls[-1] == "prepare"
        assert self.keys[-1] == key
        assert versions[self.rows[0]["id"]] == self.rows[0]["revision"]
        incoming = notice(0)
        assert all(r["id"] != incoming["id"] for r in self.rows)
        self.rows[0].update(revision=99, occurrences=2, read_at=None)
        self.rows.insert(0, incoming)

    def serve(self, route: Route, bundle: Path, fixtures: Row) -> None:
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        assert url.scheme == "https"
        assert url.netloc == "notifications.invalid"
        if path.startswith(BATCH + "/"):
            assert not url.query
            body = req.post_data_json if req.post_data else None
            if self.fault in ("expired", "forbidden") and path.endswith("/apply"):
                assert req.method == "POST"
                assert body is None
                assert req.headers["x-csrf-token"] == self.csrf
                key = req.headers["idempotency-key"]
                assert path == f"{BATCH}/{self.batches[key][2]['batch_id']}/apply"
                self.keys.append(key)
                self.calls.append("apply")
                if self.fault == "forbidden":
                    route.fulfill(status=403, json={"status": 403, "title": "禁止操作"})
                else:
                    route.fulfill(
                        status=409,
                        json={"status": 409, "title": "批次已过期，请刷新并重新确认范围"},
                    )
                return
            if self.fault == "conflict" and path == BATCH + "/prepare":
                assert req.method == "POST"
                assert body == {"mode": "all", "filter": "all"}
                assert req.headers["x-csrf-token"] == self.csrf
                key = req.headers["idempotency-key"]
                assert key
                assert key not in self.batches
                self.keys.append(key)
                self.calls.append("prepare")
                route.fulfill(status=409, json={"status": 409, "title": "幂等键已用于其他通知范围"})
                return
            receipt = self.command(req.method, path, req.headers, body)
            if self.fault == "lost" and path.endswith("/prepare"):
                route.abort("timedout")
            elif self.fault == "lost" and path.endswith("/receipt"):
                route.fulfill(status=404, json={"status": 404, "title": "尚无回执"})
            elif self.fault == "concurrent" and path.endswith("/apply"):
                route.abort("timedout")
            else:
                route.fulfill(json=receipt)
            return
        assert req.method == "GET"
        if path == "/notifications":
            route.fulfill(path=bundle / "index.html")
        elif path.startswith("/assets/"):
            file = (bundle / path[1:]).resolve(strict=True)
            assert file.is_relative_to(bundle / "assets")
            assert file.is_file()
            route.fulfill(path=file)
        elif path == NOTICES and self.fault in ("denied", "revoked"):
            code = 401 if self.fault == "revoked" else 403
            route.fulfill(status=code, json={"status": code, "title": "无权查看"})
        elif path == "/api/v1/session":
            route.fulfill(
                json={
                    **fixtures["sessionFixture"],
                    "authenticated": self.fault != "revoked",
                    "csrf_token": self.csrf,
                }
            )
        elif path == NOTICES:
            route.fulfill(json=self.listing(url.query))
        elif path == NOTICES + "/health":
            route.fulfill(json=self.health())
        elif path == "/api/v1/snapshot":
            route.fulfill(
                json={
                    **fixtures["snapshotFixture"],
                    "unread_notifications": self.health()["unread"],
                }
            )
        else:
            data = {
                **CONFIG_STATUS_API,
                "/api/v1/health": fixtures["healthFixture"],
                "/api/v1/fake/credentials": fixtures["credentialPageFixture"],
            }
            route.fulfill(json=data[path])


def layout(page: Page, alert: str = "") -> None:
    alerts = page.locator('[role="alert"]:visible')
    expect(alerts).to_have_count(int(bool(alert)))
    if alert:
        expect(alerts).to_contain_text(alert)
    assert page.evaluate("""() => {
      const selector = 'html,body,#app-workspace,main,section[aria-label="站内通知"],article,' +
        '[aria-label="通知已读操作"],[role=dialog],[role=alert],' +
        'article button,[role=dialog] button';
      return [...document.querySelectorAll(selector)].every(el => {
        const box=el.getBoundingClientRect();
        return !box.width || (box.left >= -1 && box.right <= innerWidth+1 &&
          el.scrollWidth <= el.clientWidth+1);
      });
    }""")


def press(control: Locator, key: str = "Enter") -> None:
    expect(control).to_be_enabled()
    control.scroll_into_view_if_needed()
    control.focus()
    expect(control).to_be_focused()
    control.press(key)


def repeat_enter(page: Page, control: Locator) -> None:
    """操作系统长按回车的两次按下、一次释放，不重新聚焦已禁用或消失的控件。"""
    expect(control).to_be_enabled()
    control.scroll_into_view_if_needed()
    control.focus()
    expect(control).to_be_focused()
    control.evaluate("""button=>{
      window.enterEvidence=[];
      function record(e) {
        if (e.key !== 'Enter') return;
        window.enterEvidence.push([e.isTrusted, e.repeat, button.contains(e.target)]);
        if (window.enterEvidence.length===2) window.removeEventListener('keydown',record,true);
      }
      window.addEventListener('keydown',record,true);
    }""")
    page.keyboard.down("Enter")
    try:
        page.keyboard.down("Enter")
    finally:
        page.keyboard.up("Enter")
    evidence = page.evaluate("window.enterEvidence")
    assert len(evidence) == 2
    assert evidence[0] == [True, False, True]
    assert evidence[1][:2] == [True, True]


def counts(page: Page, unread: int, active: int) -> None:
    bell = page.get_by_role("banner").get_by_role("link", name=re.compile("^通知中心"))
    check_bell(bell, unread, "danger")
    expect(bell).to_have_accessible_name(f"通知中心，{unread} 条未读，{active} 条未解除，1 条紧急")
    panel = page.get_by_role("region", name="站内通知")
    for text in (f"{unread} 条未读", f"{active} 条未解除", "其中 1 条紧急"):
        expect(panel.get_by_text(text, exact=True)).to_be_visible()
    expect(page.get_by_role("button", name=f"业务异常 {active}", exact=True)).to_be_visible()


def emit_update(page: Page, fixtures: Row, row: Row, offset: int) -> None:
    # 通过正式事件监听器通知页面，列表、铃铛和勾选全部由页面重新核实。
    snapshot = fixtures["snapshotFixture"]
    event = {
        "schema_version": "1",
        "event_id": str(int(snapshot["cursor"]) + offset),
        "epoch": snapshot["epoch"],
        "topic": "notification.updated",
        "occurred_at": datetime.now(UTC).isoformat(),
        "object_id": row["id"],
        "payload": {"resource_id": row["id"], "revision": row["revision"], "version_id": None},
    }
    page.evaluate(
        """e=>window.noticeStream.dispatchEvent(
        new MessageEvent(e.topic,{data:JSON.stringify(e),lastEventId:e.event_id}))""",
        event,
    )


def frozen_dialog(page: Page, scope: str, total: int) -> Locator:
    dialog = page.get_by_role("dialog", name="确认全部已读")
    expect(dialog).to_have_accessible_description(
        f"已固定「{scope}」范围内所有页面的 {total} 条未读通知，包括尚未加载的页面。"
    )
    expect(dialog).to_contain_text("范围固定后新到的通知和新发生的提醒仍为未读")
    expect(dialog).to_contain_text("不会解除异常")
    submit = dialog.get_by_role("button", name="确认全部已读", exact=True)
    expect(submit).to_be_enabled()
    layout(page)
    return submit


def two_tabs(
    page: Page, other: Page, store: Notices, fixtures: Row, evidence: Path | None, width: int
) -> None:
    """首要回归：确认窗口期间新增、换版各一条，最终恰好保留这两条未读。"""
    store.rows = [notice(1), notice(3)]
    for tab in (page, other):
        tab.goto(ORIGIN + "/notifications?filter=active")
        counts(tab, 2, 2)
        expect(tab.get_by_role("contentinfo")).to_contain_text("实时已连接")
    other.bring_to_front()
    other_group = other.get_by_role("group", name="通知已读操作")
    renewed = other.get_by_role("checkbox", name="选择通知：合成提醒 01", exact=True)
    processed = other.get_by_role("checkbox", name="选择通知：合成提醒 03", exact=True)
    press(renewed, "Space")
    press(processed, "Space")
    expect(other_group.get_by_role("status")).to_have_text("已选 2 条")
    page.bring_to_front()
    controls = page.get_by_role("group", name="通知已读操作")
    expect(controls.get_by_role("status")).to_have_text("已选 0 条")
    press(controls.get_by_role("button", name="全部已读", exact=True))
    frozen_dialog(page, "未解除", 2)
    assert store.calls == ["prepare"]
    key = store.keys[0]
    body, versions, receipt = store.batches[key]
    assert body == {"mode": "all", "filter": "active"}
    assert versions == {notice(n)["id"]: n + 1 for n in (1, 3)}
    assert store.health()["unread"] == 2
    store.during_confirmation(key)
    for tab in (other, page):
        emit_update(tab, fixtures, store.rows[1], 1)
        # 模态框会向无障碍树隐藏其后方的列表，直接检查新增项确实已渲染。
        expect(
            tab.locator('section[aria-label="站内通知"]').get_by_text("合成提醒 00", exact=True)
        ).to_be_attached()
    counts(other, 3, 3)
    expect(other_group.get_by_role("status")).to_have_text("已选 1 条")
    expect(renewed).not_to_be_checked()
    expect(processed).to_be_checked()
    layout(other)
    submit = frozen_dialog(page, "未解除", 2)
    if evidence:
        page.screenshot(path=evidence / f"frozen-{width}.png")
    assert store.calls == ["prepare"]
    assert receipt["status"] == "prepared"
    assert store.health()["unread"] == 3
    repeat_enter(page, submit)
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("status").filter(has_text="本次标为已读")).to_contain_text(
        "本次标为已读 1 条，原已读 0 条，未处理 1 条"
    )
    expect(page.locator('[aria-label="通知已读操作"]:focus-within')).to_have_count(1)
    assert receipt["status"] == "applied"
    assert receipt["skipped_ids"] == [notice(1)["id"]]
    assert [r["id"] for r in store.filtered("unread")] == [notice(0)["id"], notice(1)["id"]]
    emit_update(other, fixtures, store.rows[2], 2)
    for tab in (page, other):
        counts(tab, 2, 3)
        expect(tab.get_by_text("筛选结果 3 条", exact=True)).to_be_visible()
        expect(tab.get_by_role("group", name="通知已读操作").get_by_role("status")).to_have_text(
            "已选 0 条"
        )
        expect(tab.get_by_role("button", name="批量已读")).to_be_disabled()
        for n in [0, 1, 3]:
            box = tab.get_by_role("checkbox", name=f"选择通知：合成提醒 {n:02d}", exact=True)
            expect(box).not_to_be_checked()
            expect(box).to_be_enabled(enabled=n != 3)
        layout(tab)
    if evidence:
        page.get_by_role("status").filter(has_text="本次标为已读").scroll_into_view_if_needed()
        page.screenshot(path=evidence / f"retained-{width}.png")
    assert store.calls == ["prepare", "apply"]
    assert store.keys == [key, key]
    print(
        f"width={width} frozen=2 before_confirm=3 updated=1 skipped=1 unread=2 two_tabs_ok=True",
        flush=True,
    )


def exercise(page: Page, other: Page, store: Notices, fixtures: Row) -> None:
    panel = page.get_by_role("region", name="站内通知")
    controls = panel.get_by_role("group", name="通知已读操作")
    chosen = controls.get_by_role("status")
    batch = controls.get_by_role("button", name="批量已读", exact=True)
    all_read = controls.get_by_role("button", name="全部已读", exact=True)

    def box(n: int) -> Locator:
        return panel.get_by_role("checkbox", name=f"选择通知：合成提醒 {n:02d}", exact=True)

    def switch(name: str, total: int) -> None:
        button = panel.get_by_role("group", name="筛选通知").get_by_role(
            "button", name=name, exact=True
        )
        press(button)
        expect(button).to_have_attribute("aria-pressed", "true")
        expect(panel.get_by_text(f"筛选结果 {total} 条", exact=True)).to_be_visible()
        expect(chosen).to_have_text("已选 0 条")

    def confirm(scope: str, frozen: int, cancel: bool = False) -> None:
        before = len(store.calls)
        unread = store.health()["unread"]
        press(all_read)
        dialog = page.get_by_role("dialog", name="确认全部已读")
        submit = frozen_dialog(page, scope, frozen)
        assert store.calls[before:] == ["prepare"]
        key = store.keys[before]
        assert key not in store.keys[:before]
        receipt = store.batches[key][2]
        assert receipt["total"] == frozen
        assert receipt["status"] == "prepared"
        assert store.health()["unread"] == unread
        if cancel:
            page.keyboard.press("Escape")
            expect(all_read).to_be_focused()
        else:
            if store.fault == "concurrent":
                store.during_confirmation(key)
                assert store.health()["unread"] == unread + 1
                frozen_dialog(page, scope, frozen)
                assert store.calls[before:] == ["prepare"]
            repeat_enter(page, submit)
        expect(dialog).to_have_count(0)
        if cancel:
            assert store.calls[before:] == ["prepare"]
            assert receipt["status"] == "prepared"
            assert store.health()["unread"] == unread

    page.goto(ORIGIN + "/notifications")
    counts(page, 15, 12)
    expect(batch).to_be_disabled()
    expect(box(2)).to_be_disabled()
    press(box(1), "Space")
    press(box(3), "Space")
    expect(chosen).to_have_text("已选 2 条")
    expect(all_read).to_be_disabled()
    press(controls.get_by_role("button", name="取消选择"))
    expect(batch).to_be_disabled()
    press(controls.get_by_role("button", name="全选本页未读"))
    expect(chosen).to_have_text("已选 9 条")
    layout(page)
    press(panel.get_by_role("button", name="下一页"))
    expect(box(11)).to_be_visible()
    expect(chosen).to_have_text("已选 0 条")
    press(box(11), "Space")
    press(panel.get_by_role("button", name="上一页"))
    expect(box(1)).not_to_be_checked()
    expect(chosen).to_have_text("已选 0 条")
    press(box(1), "Space")
    switch("未解除", 12)
    expect(box(1)).not_to_be_checked()
    assert not store.calls
    confirm("未解除", 11, cancel=True)
    counts(page, 15, 12)
    assert store.calls == ["prepare"]
    other.goto(ORIGIN + "/notifications?filter=active")
    counts(other, 15, 12)
    expect(other.get_by_role("contentinfo")).to_contain_text("实时已连接")
    page.bring_to_front()
    assert ("active", 10) not in store.queries
    # 全部已读仅覆盖未解除筛选，含未加载的第二页。确认框打开期间新到一条，另一条换版。
    store.fault = "concurrent"
    confirm("未解除", 11)
    result = panel.get_by_role("status").filter(has_text="本次标为已读")
    expect(result).to_contain_text("本次标为已读 10 条，原已读 0 条，未处理 1 条")
    assert store.calls == ["prepare", "prepare", "apply", "receipt"]
    assert len(set(store.keys[1:])) == 1
    assert store.batches[store.keys[0]][2]["status"] == "prepared"
    assert store.batches[store.keys[1]][0] == {"mode": "all", "filter": "active"}
    assert {r["title"] for r in store.filtered("unread")} == {
        notice(n)["title"] for n in (0, 1, 13, 14, 15, 16)
    }
    expect(panel.get_by_text("筛选结果 13 条", exact=True)).to_be_visible()
    counts(page, 6, 13)
    press(result.locator("summary"))
    expect(result.get_by_role("listitem")).to_have_text("合成提醒 01")
    bill = panel.get_by_role("link", name="查看该笔预留")
    expect(bill).to_have_attribute("href", "/settings/billing?reservation=" + BILL)
    layout(page)
    # 回执恢复后，另一标签仅靠实时事件重查，也须看到范围外的四条未读。
    emit_update(other, fixtures, store.rows[1], 1)
    counts(other, 6, 13)
    expect(other.get_by_text("筛选结果 13 条", exact=True)).to_be_visible()
    layout(other)
    other.close()
    switch("未读", 6)
    expect(panel.get_by_role("navigation", name="分页")).to_have_count(0)
    # 丢失准备响应且回执暂缺，不能自动改用新批次或无提示重发。
    store.fault = "lost"
    press(box(0), "Space")
    press(box(1), "Space")
    repeat_enter(page, batch)
    check = panel.get_by_role("button", name="核实结果")
    expect(check).to_be_enabled()
    expect(chosen).to_have_text("已选 2 条")
    expect(batch).to_be_disabled()
    layout(page, "不会自动重发")
    assert store.calls[4:] == ["prepare", "receipt"]
    counts(page, 6, 13)
    store.fault = ""
    repeat_enter(page, check)
    resume = panel.get_by_role("button", name="继续本次已读")
    expect(resume).to_be_enabled()
    expect(controls).to_be_focused()
    layout(page, "尚未确认已读")
    assert store.calls[4:] == ["prepare", "receipt", "receipt"]
    repeat_enter(page, resume)
    expect(result).to_contain_text("本次标为已读 2 条，原已读 0 条，未处理 0 条")
    expect(controls).to_be_focused()
    assert store.calls[4:] == ["prepare", "receipt", "receipt", "apply"]
    assert len(set(store.keys[4:])) == 1
    assert store.keys[4] != store.keys[0]
    assert store.batches[store.keys[4]][0] == {
        "mode": "selected",
        "filter": "unread",
        "items": [{"id": notice(0)["id"], "revision": 1}, {"id": notice(1)["id"], "revision": 99}],
    }
    expect(panel.get_by_text("筛选结果 4 条", exact=True)).to_be_visible()
    expect(chosen).to_have_text("已选 0 条")
    counts(page, 4, 13)
    layout(page)
    store.fault = "forbidden"
    press(box(13), "Space")
    press(batch)
    expect(panel.get_by_role("alert")).to_contain_text("无权更改")
    layout(page, "无权更改")
    expect(batch).to_be_disabled()
    assert store.calls[8:] == ["prepare", "apply"]
    counts(page, 4, 13)
    press(panel.get_by_role("button", name="关闭本次操作"))
    expect(controls).to_be_focused()
    press(controls.get_by_role("button", name="取消选择"))
    store.fault = ""
    confirm("未读", 4)
    expect(panel.get_by_text("没有符合筛选条件的通知", exact=True)).to_be_visible()
    expect(panel.get_by_text("筛选结果 0 条", exact=True)).to_be_visible()
    counts(page, 0, 13)
    switch("未解除", 13)
    expect(bill).to_have_attribute("href", "/settings/billing?reservation=" + BILL)
    expect(box(1)).to_be_disabled()
    layout(page)
    assert store.calls[10:] == ["prepare", "apply"]
    assert len(set(store.keys)) == 5
    print("repeated_enter_single_submission=True", flush=True)
    print("notification_focus_restored=True", flush=True)


def boundaries(page: Page, store: Notices) -> None:
    """真实路由前进后退、授权代次更换和服务端过期。绝不请求登录或注销。"""
    panel = page.get_by_role("region", name="站内通知")
    controls = panel.get_by_role("group", name="通知已读操作")
    chosen = controls.get_by_role("status")
    batch = controls.get_by_role("button", name="批量已读", exact=True)
    refresh = panel.get_by_role("button", name="刷新", exact=True)
    first = panel.get_by_role("checkbox", name="选择通知：合成提醒 01")
    third = panel.get_by_role("checkbox", name="选择通知：合成提醒 03")
    active = ORIGIN + "/notifications?filter=active"
    all_url = ORIGIN + "/notifications"
    page.goto(active)
    counts(page, 15, 12)
    press(first, "Space")
    expect(chosen).to_have_text("已选 1 条")
    # 顶部铃铛会压入新的历史记录，分段筛选器本身采用 replace。
    press(page.get_by_role("banner").get_by_role("link", name=re.compile("^通知中心")))
    expect(page).to_have_url(all_url)
    expect(chosen).to_have_text("已选 0 条")
    press(third, "Space")
    page.go_back()
    expect(page).to_have_url(active)
    expect(panel.get_by_text("筛选结果 12 条", exact=True)).to_be_visible()
    expect(first).not_to_be_checked()
    expect(chosen).to_have_text("已选 0 条")
    page.go_forward()
    expect(page).to_have_url(all_url)
    expect(third).not_to_be_checked()
    expect(batch).to_be_disabled()
    # 版本推进只移除失效选择。列表权限消失时同时撤下操作及结果。
    press(first, "Space")
    press(third, "Space")
    expect(chosen).to_have_text("已选 2 条")
    store.rows[0].update(revision=9, occurrences=2)
    press(refresh)
    expect(first).not_to_be_checked()
    expect(third).to_be_checked()
    expect(chosen).to_have_text("已选 1 条")
    store.fault = "denied"
    press(refresh)
    expect(panel.get_by_text("无权查看通知，请确认当前登录状态。", exact=True)).to_be_visible()
    expect(panel.get_by_role("checkbox")).to_have_count(0)
    expect(controls).to_have_count(0)
    expect(panel.get_by_role("button", name="核实结果")).to_have_count(0)
    layout(page, "无权查看通知")
    store.fault = ""
    press(panel.get_by_role("button", name="重试通知列表"))
    expect(chosen).to_have_text("已选 0 条")
    expect(third).not_to_be_checked()
    # 401 撤下整个工作区，仅用无密码的合成会话重新连接，同 ID 也不能继承旧选择。
    press(third, "Space")
    store.fault = "revoked"
    press(refresh)
    reconnect = page.get_by_role("button", name="重新连接")
    expect(reconnect).to_be_visible()
    expect(panel).to_have_count(0)
    store.csrf = "synthetic-session-two"
    store.fault = ""
    press(reconnect)
    expect(chosen).to_have_text("已选 0 条")
    expect(third).not_to_be_checked()
    expect(batch).to_be_disabled()
    counts(page, 15, 12)
    assert not store.calls
    # 过期只能重新确认，不能把 409 当成已处理，也不能扩大到新快照。
    store.fault = "expired"
    press(third, "Space")
    press(batch)
    alert = panel.get_by_role("alert")
    expect(alert).to_contain_text("本次已读批次已过期或范围不符。请关闭后重新核对通知。")
    expect(panel.get_by_role("button", name="核实结果")).to_have_count(0)
    layout(page, "批次已过期或范围不符")
    expect(chosen).to_have_text("已选 1 条")
    expect(panel.get_by_role("button", name="继续本次已读")).to_have_count(0)
    expect(panel.get_by_role("status").filter(has_text="本次标为已读")).to_have_count(0)
    counts(page, 15, 12)
    assert store.calls == ["prepare", "apply"]
    assert len(set(store.keys)) == 1
    print("expiry_explained=True", flush=True)
    press(panel.get_by_role("button", name="关闭本次操作"))
    expect(batch).to_be_enabled()
    expect(controls).to_be_focused()
    assert store.calls == ["prepare", "apply"]
    layout(page)
    # 冻结前冲突也不得查旧键。一次事件循环内激活两次，覆盖禁用渲染前的窗口。
    store.fault = "conflict"
    press(controls.get_by_role("button", name="取消选择"))
    trigger = controls.get_by_role("button", name="全部已读", exact=True)
    expect(trigger).to_be_enabled()
    trigger.evaluate("button=>{button.click();button.click()}")
    expect(alert).to_contain_text("本次已读批次已过期或范围不符。请关闭后重新核对通知。")
    expect(panel.get_by_role("button", name="核实结果")).to_have_count(0)
    expect(panel.get_by_role("button", name="继续本次已读")).to_have_count(0)
    layout(page, "批次已过期或范围不符")
    press(panel.get_by_role("button", name="关闭本次操作"))
    expect(controls).to_be_focused()
    assert store.calls == ["prepare", "apply", "prepare"]
    assert len(set(store.keys)) == 2
    layout(page)
    # 原本可确认的快照在对话框中自然到期，前端必须阻止提交，不能依靠服务端再拒绝。
    store.fault = "short_lived"
    press(trigger)
    submit = frozen_dialog(page, "全部", 15)
    dialog = page.get_by_role("dialog", name="确认全部已读")
    expect(dialog).to_contain_text("本批次已失效，请取消后重新获取范围。", timeout=5500)
    expect(submit).to_be_disabled()
    submit.evaluate("button=>button.click()")
    layout(page)
    press(dialog.get_by_role("button", name="取消", exact=True))
    expect(trigger).to_be_focused()
    expect(panel.get_by_role("status").filter(has_text="本次标为已读")).to_have_count(0)
    counts(page, 15, 12)
    assert store.calls == ["prepare", "apply", "prepare", "prepare"]
    assert len(set(store.keys)) == 3
    assert store.batches[store.keys[-1]][2]["status"] == "prepared"
    layout(page)
    print("expired_before_confirm_blocked=True", flush=True)


def verify(
    browser: Browser,
    bundle: Path,
    fixtures: Row,
    width: int,
    height: int,
    *,
    scenario: str,
    evidence: Path | None = None,
) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=width < 768,
        is_mobile=width < 768,
        service_workers="block",
        accept_downloads=False,
        reduced_motion="reduce",
    )
    store = Notices(fixtures["sessionFixture"]["csrf_token"])

    def route_request(route: Route) -> None:
        try:
            store.serve(route, bundle, fixtures)
        except Exception as exc:
            store.failed.append(type(exc).__name__)
            route.abort()

    context.route("**/*", route_request)
    context.route_web_socket("**/*", lambda socket: socket.close())
    context.add_init_script("""window.EventSource=class extends EventTarget{
      constructor(){super();window.noticeStream=this;
        queueMicrotask(()=>this.onopen?.(new Event("open")))}
      close(){}
    }""")
    try:
        page = context.new_page()
        other = None if scenario == "boundaries" else context.new_page()
        for tab in context.pages:
            tab.set_default_timeout(5000)
            tab.on("pageerror", lambda _: store.failed.append("page_error"))
        if other is None:
            boundaries(page, store)
        elif scenario == "two_tabs":
            two_tabs(page, other, store, fixtures, evidence, width)
        else:
            assert scenario == "exercise"
            exercise(page, other, store, fixtures)
    finally:
        context.close()
        assert not store.failed, store.failed
    print(f"UI-029 width={width} scenario={scenario} passed", flush=True)


def new_evidence_dir(bundle: Path, target: Path) -> Path:
    folder = target.resolve()
    if folder.is_relative_to(bundle) or target.is_symlink():
        raise ValueError("证据目录不能位于原包内或使用符号链接")
    folder.mkdir(mode=0o700, exist_ok=False)
    return folder


if __name__ == "__main__":
    require_local_browser()
    if len(sys.argv) not in (2, 3) or not __debug__:
        raise SystemExit(2)
    bundle = Path(sys.argv[1]).resolve(strict=True)
    if not (bundle / "index.html").resolve(strict=True).is_relative_to(bundle):
        raise SystemExit(2)
    # 可选证据目录只收合成环境截图，禁止复用已有目录或写入静态包。
    output = None
    if len(sys.argv) == 3:
        output = new_evidence_dir(bundle, Path(sys.argv[2]))
    fixtures = json.loads(
        subprocess.check_output(
            [
                "node",
                "--experimental-strip-types",
                "-e",
                'import("./src/test/fixtures.ts").then(x=>console.log(JSON.stringify(x)))',
            ],
            cwd=HERE.parent,
        )
    )
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(
            channel="chrome",
            chromium_sandbox=True,
            args=[
                "--disable-background-networking",
                "--no-proxy-server",
                "--host-resolver-rules=MAP * ~NOTFOUND",
            ],
        )
        try:
            for w, h in ((1440, 900), (390, 844), (320, 640)):
                verify(chrome, bundle, fixtures, w, h, scenario="two_tabs", evidence=output)
            for w, h in ((1440, 900), (390, 844), (320, 640)):
                verify(chrome, bundle, fixtures, w, h, scenario="exercise")
                if w in (1440, 320):
                    verify(chrome, bundle, fixtures, w, h, scenario="boundaries")
        finally:
            chrome.close()
