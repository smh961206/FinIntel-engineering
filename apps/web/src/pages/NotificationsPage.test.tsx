import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";

import { App } from "../App";
import type { ApiSchemas } from "../api/client";
import type { Notice } from "../api/notifications";
import { formatBeijingTime } from "../lib/utils";
import { sessionFixture, snapshotFixture, taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { BrowserEventSource } from "../test/setup";

const id = "10000000-0000-4000-8000-000000000001";
const item: Notice = {
  id,
  title: "直播检测需要本人验证",
  body: "请核验抖音授权。",
  target: "auth",
  reason: "AUTH_VERIFY",
  object_id: null,
  platform: "douyin",
  severity: "critical",
  created_at: "2026-12-26T06:53:20Z",
  last_seen_at: "2026-12-26T06:54:35Z",
  occurrences: 2,
  resolved_at: null,
  resolution: null,
  read_at: null,
  revision: 1,
};
function health(
  changes: Partial<ApiSchemas["NotificationHealth"]> = {},
): ApiSchemas["NotificationHealth"] {
  return {
    status: "attention",
    checked_at: new Date().toISOString(),
    active: 1,
    critical: 1,
    unread: 1,
    ...changes,
  };
}
function page(items: Notice[], total = items.length, next_cursor: string | null = null) {
  return HttpResponse.json({ items, total, next_cursor } satisfies ApiSchemas["NotificationPage"]);
}
function open(path = "/notifications") {
  window.history.replaceState({}, "", path);
  render(<App />);
}
const api = "*/api/v1/notifications";

it("从任意页面用键盘进入通知、查看详情，已读与解除独立，授权复用现有面板", async () => {
  const user = userEvent.setup();
  let current = item;
  const headers: Headers[] = [];
  server.use(
    http.get(api + "/health", () => HttpResponse.json(health({ unread: current.read_at ? 0 : 1 }))),
    http.get(api, () => page([current])),
    http.get(api + "/" + id, () => HttpResponse.json(current)),
    http.post(api + "/" + id + "/:action", ({ request, params }) => {
      headers.push(request.headers);
      current = {
        ...current,
        revision: current.revision + 1,
        read_at: params.action === "read" ? new Date().toISOString() : null,
      };
      return HttpResponse.json({ ok: true });
    }),
  );
  open("/contents");
  const bell = await screen.findByRole("link", { name: "通知中心，1 条未读" });
  bell.focus();
  await user.keyboard("{Enter}");
  const title = await screen.findByRole("button", { name: item.title }, { timeout: 5000 });
  expect(screen.getByRole("tab", { name: "通知中心" })).toBeVisible();
  expect(screen.getByText("首次 2026/12/26 14:53:20")).toBeVisible();
  expect(screen.getByText("共 2 次")).toBeVisible();
  await user.click(title);
  const dialog = await screen.findByRole("dialog");
  expect(await within(dialog).findByText(item.body)).toBeVisible();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(title).toHaveFocus());
  await user.click(screen.getByRole("button", { name: "标为已读" }));
  await screen.findByRole("link", { name: "通知中心，0 条未读" });
  expect(screen.getByText("1 条未解除")).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "标为未读" }));
  await screen.findByRole("link", { name: "通知中心，1 条未读" });
  expect(headers).toHaveLength(2);
  for (const [index, header] of headers.entries()) {
    expect(header.get("If-Match")).toBe(`"notification-revision-${index + 1}"`);
    expect(header.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
    expect(header.get("Idempotency-Key")).toBeTruthy();
  }
  expect(headers[0]?.get("Idempotency-Key")).not.toBe(headers[1]?.get("Idempotency-Key"));
  await user.click(screen.getByRole("button", { name: "平台授权" }));
  expect(await screen.findByTestId("platform-credential-douyin")).toBeVisible();
});

it("续页失败原地重试，切换筛选从首页开始，历史未读仍保留解除依据", async () => {
  const user = userEvent.setup();
  let fail = true;
  const queries: [string | null, string | null][] = [];
  server.use(
    http.get(api, ({ request }) => {
      const q = new URL(request.url).searchParams;
      const filter = q.get("filter"),
        cursor = q.get("cursor");
      queries.push([filter, cursor]);
      if (filter === "resolved")
        return page([{ ...item, resolved_at: item.last_seen_at, resolution: "已恢复检测" }]);
      if (filter === "active") return page([]);
      if (cursor) {
        if (fail) {
          fail = false;
          return HttpResponse.json({}, { status: 503 });
        }
        return page([{ ...item, id: taskFixture.id, title: "续页验证" }], 11);
      }
      return page([item], 11, "second");
    }),
  );
  open();
  await user.click(await screen.findByRole("button", { name: "下一页" }));
  expect(await screen.findByText("下一页加载失败")).toBeVisible();
  expect(screen.getByText(item.title)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "重试加载" }));
  await screen.findByText("续页验证");
  const filters = within(screen.getByRole("group", { name: "筛选通知" }));
  for (const filter of ["未读", "未解除", "已解除"]) {
    await user.click(filters.getByRole("button", { name: filter }));
    if (filter === "未解除") await screen.findByText("没有符合筛选条件的通知");
    else await screen.findByText(item.title);
  }
  expect(queries.slice(-3)).toEqual([
    ["unread", null],
    ["active", null],
    ["resolved", null],
  ]);
  expect(screen.getByText(/已恢复检测/)).toBeVisible();
  expect(screen.getByRole("button", { name: "标为已读" })).toBeEnabled();
});

it("过期巡检和刷新失败均保留上次核验及未读，冲突不乐观修改", async () => {
  const user = userEvent.setup();
  const checked_at = new Date(Date.now() - 91000).toISOString();
  let offline = false;
  let writes = 0;
  server.use(
    http.get(api + "/health", () =>
      offline
        ? HttpResponse.json({}, { status: 503 })
        : HttpResponse.json(health({ status: "ok", active: 0, critical: 0, checked_at })),
    ),
    http.get(api, () => (offline ? HttpResponse.json({}, { status: 503 }) : page([item]))),
    http.post(api + "/" + id + "/read", () => {
      writes++;
      return HttpResponse.json({}, { status: 412 });
    }),
  );
  open();
  await screen.findByRole("link", { name: /业务状态未知，上次核验/ });
  const toggle = await screen.findByRole("button", { name: "标为已读" });
  await user.click(toggle);
  expect(await screen.findByText(/通知已发生变化/)).toBeVisible();
  expect(writes).toBe(1);
  expect(toggle).toBeEnabled();
  offline = true;
  await user.click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByRole("button", { name: "重试业务巡检" });
  expect(screen.getByText("上次核验 " + formatBeijingTime(checked_at))).toBeVisible();
  expect(screen.getByRole("link", { name: "通知中心，1 条未读" })).toBeVisible();
  expect(screen.getByText(item.title)).toBeVisible();
  expect(screen.queryByText("业务正常")).toBeNull();
});

it("其他标签的通知更新、断线重连、游标重建均重读通知与快照", async () => {
  let current = item;
  let snapshots = 0;
  server.use(
    http.get(api + "/health", () => HttpResponse.json(health({ unread: current.read_at ? 0 : 1 }))),
    http.get(api, () => page([current])),
    http.get("*/api/v1/snapshot", () => {
      snapshots++;
      return HttpResponse.json(snapshotFixture);
    }),
  );
  open();
  await screen.findByText(item.title);
  const source = BrowserEventSource.instances.at(-1);
  if (!source) throw new Error("没有事件连接");
  current = { ...item, read_at: item.last_seen_at, revision: 2 };
  const event = {
    schema_version: "1",
    epoch: snapshotFixture.epoch,
    event_id: "11",
    occurred_at: item.last_seen_at,
    object_id: id,
    topic: "notification.updated",
    payload: { resource_id: id, revision: 2, version_id: null },
  };
  const change = new MessageEvent(event.topic, { data: JSON.stringify(event), lastEventId: "11" });
  act(() => {
    source.dispatchEvent(change);
  });
  await screen.findByRole("button", { name: "标为未读" });
  await screen.findByRole("link", { name: "通知中心，0 条未读" });
  expect(snapshots).toBeGreaterThan(1);
  const count = snapshots;
  current = { ...item, title: "断线补读", revision: 3 };
  act(() => {
    source.onerror?.(new Event("error"));
    source.onopen?.(new Event("open"));
  });
  await screen.findByText("断线补读");
  expect(snapshots).toBeGreaterThan(count);
  current = { ...current, title: "游标重建后补读", revision: 4 };
  act(() => {
    source.dispatchEvent(
      new MessageEvent("stream.reset", { data: JSON.stringify({ reason: "cursor_expired" }) }),
    );
  });
  await screen.findByText("游标重建后补读");
});

it("来源只使用允许的路由和 UUID，账单按任务定位，无效目标不开放外链", async () => {
  const user = userEvent.setup();
  const task = taskFixture.id;
  const rows = [
    { ...item, target: "billing", object_id: task },
    { ...item, target: "task", object_id: task },
    { ...item, target: "task", object_id: "https://example.invalid/private" },
    { ...item, target: "live", object_id: task, reason: "RECORDING_STALLED" },
    { ...item, target: "live", object_id: task, reason: "PIPELINE_TASK_MISSING" },
    { ...item, target: "monitors", object_id: task },
    { ...item, target: "system", object_id: null, body: "https://example.invalid/blocked" },
  ] satisfies Notice[];
  let q: string | null = null;
  server.use(
    http.get(api, () => page(rows.map((row, i) => ({ ...row, id: id.slice(0, -1) + String(i) })))),
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      q = new URL(request.url).searchParams.get("q");
      return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
    }),
  );
  open();
  const list = within(await screen.findByRole("region", { name: "站内通知" }));
  expect(await list.findByText("来源已删除或无权查看")).toBeVisible();
  for (const [label, path] of [
    ["任务详情", "/tasks/" + task],
    ["录制诊断", "/live/" + task],
    ["AI 处理进度", "/live/" + task],
    ["直播监控", "/live?monitor=" + task],
  ] as const)
    expect(list.getByRole("link", { name: label })).toHaveAttribute("href", path);
  expect(list.getAllByRole("link")).toHaveLength(5);
  await user.click(list.getByRole("link", { name: "用量与费用" }));
  await waitFor(() => expect(q).toBe(task), { timeout: 5000 });
});

it("未登录时不读取通知，登录后无权读取不展示假空状态", async () => {
  let requests = 0;
  server.use(
    http.get("*/api/v1/session", () =>
      HttpResponse.json({ ...sessionFixture, authenticated: false, password_required: true }),
    ),
    http.get(api + "*", () => {
      requests++;
      return HttpResponse.json({}, { status: 403 });
    }),
  );
  open();
  await screen.findByRole("button", { name: "进入 FinIntel" });
  expect(requests).toBe(0);
  server.use(http.get("*/api/v1/session", () => HttpResponse.json(sessionFixture)));
  fireEvent.change(screen.getByLabelText(/密码/), { target: { value: "fixture" } });
  server.use(http.post("*/api/v1/session/login", () => HttpResponse.json(sessionFixture)));
  fireEvent.click(screen.getByRole("button", { name: "进入 FinIntel" }));
  expect(await screen.findByText("无权查看通知，请确认当前登录状态。")).toBeVisible();
  expect(screen.queryByText("暂无通知记录")).toBeNull();
});

it.each([
  ["RECORDING_MISSING", "录制诊断"],
  ["PIPELINE_TASK_MISSING", "AI 处理进度"],
] as const)("从 %s 直接进入本场 %s", async (reason, label) => {
  const user = userEvent.setup();
  const session = {
    id: taskFixture.id,
    creator_id: id,
    content_id: id,
    platform: "douyin",
    platform_state: "LIVE",
    session_state: "ACTIVE",
    recording_state: "NOT_RECORDED",
    recording_stop_reason: "NETWORK",
    ai_state: "UNKNOWN",
    started_at: null,
    ended_at: null,
    recorded_ms: 0,
    lag_ms: null,
    detected_at: item.created_at,
    revision: 1,
    stage_health: [],
  } satisfies ApiSchemas["LiveSession"];
  server.use(
    http.get(api, () => page([{ ...item, reason, target: "live", object_id: session.id }])),
    http.get("*/api/v1/live-sessions/" + session.id, () => HttpResponse.json(session)),
  );
  open();
  await user.click(await screen.findByRole("link", { name: label }));
  expect(await screen.findByRole("dialog", { name: label }, { timeout: 5000 })).toBeVisible();
});
