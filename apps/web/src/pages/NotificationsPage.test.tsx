import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { createRef, useState } from "react";
import { beforeAll, expect, it, vi } from "vitest";

import { App } from "../App";
import type { ApiSchemas } from "../api/client";
import { markNotificationsRead, NoticeReadError, type Notice } from "../api/notifications";
import { formatBeijingTime } from "../lib/utils";
import { sessionFixture, snapshotFixture, taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { BrowserEventSource } from "../test/setup";
import { NotificationReadActions } from "./NotificationReadActions";
import { useNotificationSelection } from "./useNotificationSelection";

beforeAll(async () => {
  await import("./NotificationsPage");
  await import("./LivePage");
});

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

const editorial: Notice = {
  ...item,
  title: "时间轴文案待核对",
  body: "共 2 处，涉及处理术语、博主称谓。",
  target: "live",
  object_id: taskFixture.id,
  reason: "EDITORIAL_TIMELINE",
  severity: "warning",
};
const issue: ApiSchemas["EditorialIssue"] = {
  location: "时间轴 09:17",
  heading: "直播读稿延续",
  text: '本窗主播提到 <a href="https://example.invalid">消息</a>',
  reasons: ["处理术语", "博主称谓"],
};

function notificationUpdated() {
  const source = BrowserEventSource.instances.at(-1);
  if (!source) throw new Error("没有事件连接");
  const event = {
    schema_version: "1",
    epoch: snapshotFixture.epoch,
    event_id: "11",
    occurred_at: item.last_seen_at,
    object_id: id,
    topic: "notification.updated",
    payload: { resource_id: id, revision: 2, version_id: null },
  };
  act(() => {
    source.dispatchEvent(
      new MessageEvent(event.topic, { data: JSON.stringify(event), lastEventId: "11" }),
    );
  });
  return source;
}

it("文案巡检只在打开详情后逐条展示原文、位置与原因，保留原字句且不解析链接", async () => {
  const user = userEvent.setup();
  const second = {
    location: "时间轴 10:26",
    heading: "",
    text: "https://example.invalid/next",
    reasons: ["内容重复"],
  };
  let requests = 0;
  server.use(
    http.get(api, () => page([editorial])),
    http.get(api + "/" + id, () => {
      requests++;
      return HttpResponse.json({ ...editorial, quality_issues: [issue, second] });
    }),
  );
  open();
  const trigger = await screen.findByRole("button", { name: /时间轴文案待核对.*查看问题原文/ });
  expect(requests).toBe(0);
  trigger.focus();
  await user.keyboard("{Enter}");
  const dialog = within(await screen.findByRole("dialog", { name: "通知详情" }));
  const original = await dialog.findByRole("region", { name: "问题原文" });
  const rows = within(original).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent(issue.location);
  expect(rows[0]).toHaveTextContent("处理术语 · 博主称谓");
  expect(rows[0]).toHaveTextContent(issue.heading);
  expect(rows[0]).toHaveTextContent(issue.text);
  expect(rows[1]).toHaveTextContent(second.location);
  expect(rows[1]).toHaveTextContent("内容重复");
  expect(rows[1]).toHaveTextContent(second.text);
  expect(within(original).queryByRole("link")).toBeNull();
  // 原文即使包含链接也不解析。详情底部只能从服务端核验的场次标识构造站内路径。
  expect(dialog.getAllByRole("link")).toHaveLength(1);
  expect(dialog.getByRole("link", { name: "查看场次正文" })).toHaveAttribute(
    "href",
    "/live/" + taskFixture.id,
  );
  await user.keyboard("{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
  server.use(http.get(api + "/" + id, () => HttpResponse.json({}, { status: 403 })));
  await user.click(trigger);
  expect(await screen.findByText("无权查看通知，请确认当前登录状态。")).toBeVisible();
  expect(screen.queryByText(issue.text)).toBeNull();
  expect(within(screen.getByRole("dialog")).queryByRole("link")).toBeNull();
});

it("总结文案只展示前 20 处，收到变更后在新详情返回前撤下原文", async () => {
  const user = userEvent.setup();
  const summary: Notice = { ...editorial, reason: "EDITORIAL_SUMMARY", title: "总结文案待核对" };
  const issues = Array.from({ length: 21 }, (_, i) => ({ ...issue, location: `专题 ${i + 1}` }));
  let release: () => void = () => {};
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  let updated = false;
  server.use(
    http.get(api, () => page([summary])),
    http.get(api + "/" + id, async () => {
      if (!updated) return HttpResponse.json({ ...summary, quality_issues: issues });
      await pending;
      return HttpResponse.json({
        ...summary,
        revision: 2,
        quality_issues: [{ ...issue, text: "修订后的原文" }],
      });
    }),
  );
  open();
  await user.click(await screen.findByRole("button", { name: /查看问题原文/ }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(await dialog.findByText("专题 20")).toBeVisible();
  expect(dialog.queryByText("专题 21")).toBeNull();
  updated = true;
  notificationUpdated();
  try {
    await waitFor(() => expect(dialog.queryByText("专题 20")).toBeNull());
  } finally {
    release();
  }
  expect(await dialog.findByText("修订后的原文")).toBeVisible();
});

it.each(["详情失败", "原文缺失", "来源隐藏", "通知解除", "列表版本更新", "列表刷新失败"])(
  "文案巡检刷新后%s时撤下旧原文",
  async (scenario) => {
    const user = userEvent.setup();
    let updated = false;
    server.use(
      http.get(api, () => {
        if (updated && scenario === "列表刷新失败") return HttpResponse.json({}, { status: 503 });
        return page([{ ...editorial, revision: updated && scenario === "列表版本更新" ? 2 : 1 }]);
      }),
      http.get(api + "/" + id, () => {
        const detail = { ...editorial, quality_issues: [issue] };
        if (!updated) return HttpResponse.json(detail);
        if (scenario === "详情失败") return HttpResponse.json({}, { status: 503 });
        return HttpResponse.json({
          ...detail,
          title: "最新通知详情",
          object_id: scenario === "来源隐藏" ? null : detail.object_id,
          resolved_at: scenario === "通知解除" ? item.last_seen_at : null,
          quality_issues: scenario === "原文缺失" ? null : detail.quality_issues,
        });
      }),
    );
    open();
    await user.click(await screen.findByRole("button", { name: /查看问题原文/ }));
    expect(await screen.findByText(issue.text)).toBeVisible();
    updated = true;
    notificationUpdated();
    if (scenario === "详情失败") await screen.findByRole("button", { name: "重试通知详情" });
    else await screen.findByText("最新通知详情");
    await waitFor(() => expect(screen.queryByText(issue.text)).toBeNull());
    if (scenario === "原文缺失") expect(screen.getByText("暂无可查看的问题原文。")).toBeVisible();
    if (["来源隐藏", "详情失败", "列表版本更新", "列表刷新失败"].includes(scenario))
      expect(within(screen.getByRole("dialog")).queryByRole("link")).toBeNull();
  },
);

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
  const bell = await screen.findByRole("link", {
    name: "通知中心，1 条未读，1 条未解除，1 条紧急",
  });
  expect(bell.textContent).toBe("1");
  expect(bell).toHaveClass("text-danger");
  expect(bell).not.toHaveAttribute("aria-current");
  expect(bell).toHaveAttribute("title", expect.stringContaining("标为已读不会解除异常"));
  bell.focus();
  await user.keyboard("{Enter}");
  const title = await screen.findByRole("button", { name: item.title }, { timeout: 5000 });
  expect(bell).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("tab", { name: "通知中心" })).toBeVisible();
  expect(screen.getByText("首次 2026/12/26 14:53")).toBeVisible();
  expect(screen.getByText("共 2 次")).toBeVisible();
  await user.click(title);
  const dialog = await screen.findByRole("dialog");
  expect(await within(dialog).findByText(item.body)).toBeVisible();
  expect(within(dialog).getByText("未解除")).toBeVisible();
  expect(within(dialog).getByText("未读")).toBeVisible();
  expect(within(dialog).getByText("抖音 · 平台授权")).toBeVisible();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(title).toHaveFocus());
  await user.click(screen.getByRole("button", { name: "标为已读" }));
  await screen.findByRole("link", { name: "通知中心，0 条未读，1 条未解除，1 条紧急" });
  expect(bell.textContent).toBe("");
  expect(bell).toHaveClass("text-danger");
  expect(screen.getByRole("button", { name: "业务异常 1" })).toBeVisible();
  expect(screen.getByText("1 条未解除")).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "标为未读" }));
  await screen.findByRole("link", { name: "通知中心，1 条未读，1 条未解除，1 条紧急" });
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

it("从详情直接打开对应平台授权，只关闭本次详情，不标为已读", async () => {
  const user = userEvent.setup();
  let writes = 0;
  server.use(
    http.get(api, () => page([item])),
    http.get(api + "/" + id, () => HttpResponse.json(item)),
    http.post(api + "/" + id + "/read", () => {
      writes++;
      return HttpResponse.json({ ok: true });
    }),
  );
  open();
  await user.click(await screen.findByRole("button", { name: item.title }));
  const dialog = within(await screen.findByRole("dialog", { name: "通知详情" }));
  await user.click(await dialog.findByRole("button", { name: "平台授权" }));
  expect(await screen.findByTestId("platform-credential-douyin")).toBeVisible();
  expect(screen.queryByRole("dialog", { name: "通知详情" })).toBeNull();
  expect(writes).toBe(0);
});

it.each([
  ["unread", "active", "查看未解除异常", "标为已读不会解除异常。"],
  ["active", "unread", "查看未读通知", "异常解除后，未读记录仍会保留。"],
] as const)("当前 %s 为空时，按巡检结果切换到 %s", async (from, to, action, hint) => {
  const user = userEvent.setup();
  const active = to === "active";
  const current = active
    ? { ...item, read_at: item.last_seen_at }
    : { ...item, resolved_at: item.last_seen_at, resolution: "已恢复检测" };
  server.use(
    http.get(api + "/health", () =>
      HttpResponse.json(health(active ? { unread: 0 } : { status: "ok", active: 0, critical: 0 })),
    ),
    http.get(api, ({ request }) =>
      page(new URL(request.url).searchParams.get("filter") === to ? [current] : []),
    ),
  );
  open("/notifications?filter=" + from);
  expect(await screen.findByText(hint)).toBeVisible();
  await user.click(screen.getByRole("button", { name: action }));
  expect(await screen.findByText(item.title)).toBeVisible();
  expect(location.search).toBe("?filter=" + to);
  expect(screen.getByRole("button", { name: active ? "标为未读" : "标为已读" })).toBeVisible();
});

it("核验过期时保留计数，空列表不按旧计数建议切换", async () => {
  server.use(
    http.get(api + "/health", () =>
      HttpResponse.json(
        health({ unread: 0, checked_at: new Date(Date.now() - 91_000).toISOString() }),
      ),
    ),
    http.get(api, () => page([])),
  );
  open("/notifications?filter=unread");
  expect(await screen.findByText("巡检状态待确认，请稍后刷新。")).toBeVisible();
  expect(await screen.findByText("1 条未解除")).toBeVisible();
  expect(screen.queryByRole("button", { name: "查看未解除异常" })).toBeNull();
  expect(screen.getByRole("button", { name: "查看全部通知" })).toBeVisible();
});

it("系统状态和通知中心共用核验结果，详情可直达未解除，恢复后仍保留未读", async () => {
  const user = userEvent.setup();
  const checked = new Date().toISOString();
  let current = health({ active: 2, critical: 0, checked_at: checked });
  let checks = 0;
  server.use(
    http.get(api + "/health", () => {
      checks++;
      return HttpResponse.json(current);
    }),
  );
  open("/contents");
  await user.click(await screen.findByRole("button", { name: "业务异常 2" }));
  const dialog = within(screen.getByRole("dialog", { name: "系统状态" }));
  const inspection = within(dialog.getByRole("region", { name: "业务巡检" }));
  expect(inspection.getByText("2 条未解除")).toBeVisible();
  expect(inspection.getByText("上次核验 " + formatBeijingTime(checked))).toBeVisible();
  expect(dialog.getByRole("region", { name: "基础服务" })).toHaveTextContent("服务响应");
  await user.click(inspection.getByRole("link", { name: "查看未解除异常" }));
  await screen.findByRole("heading", { name: "通知中心" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(location.search).toBe("?filter=active");
  expect(screen.getByRole("link", { name: "通知中心，1 条未读，2 条未解除" })).toHaveClass(
    "text-warning",
  );
  expect(checks).toBe(1);
  current = health({ status: "ok", active: 0, critical: 0 });
  notificationUpdated();
  await screen.findByRole("button", { name: "系统正常" });
  const bell = screen.getByRole("link", { name: "通知中心，1 条未读" });
  expect(bell).toHaveTextContent("1");
  expect(bell).not.toHaveClass("text-warning");
  expect(screen.getByText("0 条未解除")).toBeVisible();
});

it.each([503, 403])("巡检刷新返回 %i 时不报正常，仅临时故障可保留旧告警", async (status) => {
  let failed = false;
  server.use(
    http.get(api + "/health", () =>
      failed ? HttpResponse.json({}, { status }) : HttpResponse.json(health()),
    ),
  );
  open();
  await screen.findByRole("button", { name: "业务异常 1" });
  failed = true;
  await userEvent.click(await screen.findByRole("button", { name: "刷新" }));
  await screen.findByRole("button", { name: "状态未知" });
  const bell = within(screen.getByRole("banner", { name: "全局工具栏" })).getByRole("link", {
    name: /^通知中心，/,
  });
  expect(bell).toHaveAccessibleName(
    status === 503
      ? "通知中心，1 条未读，业务状态未知，1 条未解除，1 条紧急"
      : "通知中心，未读数未知，业务状态未知",
  );
  expect(bell.textContent).toBe(status === 503 ? "1" : "");
  expect(screen.queryByText("系统正常")).toBeNull();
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
  await screen.findByRole("button", { name: "状态未知" });
  const toggle = await screen.findByRole("button", { name: "标为已读" });
  act(() => {
    toggle.click();
    toggle.click();
  });
  expect(await screen.findByText(/通知已发生变化/)).toBeVisible();
  expect(writes).toBe(1);
  expect(toggle).toBeEnabled();
  offline = true;
  await user.click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByRole("button", { name: "重试业务巡检" });
  expect(screen.getByText("上次核验 " + formatBeijingTime(checked_at))).toBeVisible();
  expect(screen.getByRole("link", { name: "通知中心，1 条未读，业务状态未知" })).toBeVisible();
  expect(screen.getByText(item.title)).toBeVisible();
  expect(screen.queryByText(/业务正常|系统正常/)).toBeNull();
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
  await userEvent.click(screen.getByRole("checkbox", { name: "选择通知：" + item.title }));
  expect(screen.getByText("已选 1 条")).toBeVisible();
  current = { ...item, read_at: item.last_seen_at, revision: 2 };
  const source = notificationUpdated();
  await screen.findByRole("button", { name: "标为未读" });
  await screen.findByRole("link", { name: "通知中心，0 条未读，1 条未解除，1 条紧急" });
  expect(screen.getByText("已选 0 条")).toBeVisible();
  expect(snapshots).toBeGreaterThan(1);
  const count = snapshots;
  current = { ...item, title: "断线补读", revision: 3 };
  act(() => {
    source.onerror?.(new Event("error"));
    source.onopen?.(new Event("open"));
  });
  await screen.findByText("断线补读");
  await screen.findByRole("link", { name: "通知中心，1 条未读，1 条未解除，1 条紧急" });
  expect(screen.getByRole("checkbox", { name: "选择通知：断线补读" })).not.toBeChecked();
  expect(screen.getByRole("button", { name: "批量已读" })).toBeDisabled();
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
    { ...item, target: "billing", reservation_id: "../tasks", object_id: null },
    { ...item, target: "task", object_id: task },
    { ...item, target: "task", object_id: "https://example.invalid/private" },
    { ...item, target: "live", object_id: task, reason: "RECORDING_STALLED" },
    { ...item, target: "live", object_id: task, reason: "PIPELINE_TASK_MISSING" },
    { ...item, target: "monitors", object_id: task },
    { ...item, target: "system", object_id: null, body: "https://example.invalid/blocked" },
    { ...item, target: "system", object_id: null, reason: "MEDIA_SPACE_CRITICAL" },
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
  expect(list.getByText("没有可定位的预留或任务编号")).toBeVisible();
  for (const [label, path] of [
    ["任务详情", "/tasks/" + task],
    ["录制诊断", "/live/" + task],
    ["AI 处理进度", "/live/" + task],
    ["直播监控", "/live?monitor=" + task],
    ["查看异常与诊断", "/settings/health"],
    ["查看存储空间", "/settings/storage"],
  ] as const)
    expect(list.getByRole("link", { name: label })).toHaveAttribute("href", path);
  expect(list.getAllByRole("link")).toHaveLength(7);
  await user.click(list.getByRole("link", { name: "查看该任务费用" }));
  await waitFor(() => expect(q).toBe(task), { timeout: 5000 });
  expect(screen.getByText(/已按任务编号筛选/)).toBeVisible();
});

it("损坏的单笔或单账号定位不能扩大范围，聚合监控与旧账单明确标注范围", async () => {
  const rows = [
    { ...item, target: "billing", reservation_id: "not-an-id", object_id: taskFixture.id },
    { ...item, target: "billing", reservation_id: null, object_id: taskFixture.id },
    { ...item, target: "monitors", object_id: "bad" },
    { ...item, target: "monitors", reason: "MONITOR_LIMITED", object_id: null },
  ] satisfies Notice[];
  const notices = rows.map((row, i) => ({ ...row, id: id.slice(0, -1) + String(i) }));
  server.use(
    http.get(api, () => page(notices)),
    http.get(api + "/:id", ({ params }) =>
      HttpResponse.json(notices.find((row) => row.id === params.id)),
    ),
  );
  open();
  const articles = await screen.findAllByRole("article");
  const actions = ["查看该任务费用", "查看全部监控"] as const;
  expect(screen.getByRole("link", { name: actions[0] })).toHaveAttribute(
    "href",
    "/settings/billing?task=" + taskFixture.id,
  );
  expect(screen.getByRole("link", { name: actions[1] })).toHaveAttribute(
    "href",
    "/live?monitor=all",
  );
  for (const index of [0, 2]) {
    const article = articles[index];
    if (!article) throw new Error("缺少无效定位样本");
    expect(within(article).queryByRole("link")).toBeNull();
    await userEvent.click(within(article).getByRole("button", { name: item.title }));
    const detail = within(await screen.findByRole("dialog"));
    expect(await detail.findByText(item.body)).toBeVisible();
    expect(detail.queryByRole("link")).toBeNull();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  }
});

it("同一任务的多笔预留逐笔定位，任务不可见时仍能按预留核账", async () => {
  const reservations = [id, id.slice(0, -1) + "2", id.slice(0, -1) + "3"];
  const requests: URLSearchParams[] = [];
  server.use(
    http.get(api, () =>
      page(
        reservations.map((reservation, i) => ({
          ...item,
          id: reservation,
          reason: "BILLING_UNKNOWN",
          target: "billing",
          object_id: i === 2 ? null : taskFixture.id,
          reservation_id: reservation,
        })),
      ),
    ),
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
    }),
  );
  open();
  const links = await screen.findAllByRole("link", { name: "查看该笔预留" });
  expect(screen.getAllByText(/请先核对该笔预留和供应商账单，确认前请勿重复提交/)).toHaveLength(3);
  expect(links.map((link) => link.getAttribute("href"))).toEqual(
    reservations.map((reservation) => "/settings/billing?reservation=" + reservation),
  );
  const user = userEvent.setup();
  const second = links[1];
  if (!second) throw new Error("缺少第二笔预留入口");
  await user.click(second);
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe(reservations[1]));
  expect(screen.getByText(/已按预留编号定位/)).toBeVisible();
  await user.selectOptions(screen.getByLabelText("结算状态"), "unknown");
  await waitFor(() => expect(requests.at(-1)?.get("state")).toBe("unknown"));
  expect(requests.at(-1)?.get("q")).toBe(reservations[1]);
  expect(new URLSearchParams(window.location.search).get("reservation")).toBe(reservations[1]);
  await user.click(screen.getByRole("button", { name: "移除预留范围" }));
  await waitFor(() => expect(requests.at(-1)?.has("q")).toBe(false));
  expect(requests.at(-1)?.get("state")).toBe("unknown");
  expect(window.location.pathname).toBe("/settings/billing");
  expect(window.location.search).toBe("?tab=calls");

  window.history.back();
  expect(await screen.findByRole("region", { name: "站内通知" })).toBeVisible();
  window.history.forward();
  expect(await screen.findByLabelText("结算状态")).toHaveValue("unknown");
  expect(screen.queryByRole("button", { name: "移除预留范围" })).toBeNull();
  expect(window.location.search).toBe("?tab=calls");
});

it("通知列表刷新被拒绝后清除旧内容、来源和操作，重试可恢复", async () => {
  let denied = false;
  server.use(http.get(api, () => (denied ? HttpResponse.json({}, { status: 403 }) : page([item]))));
  open();
  await screen.findByText(item.title);
  denied = true;
  await userEvent.click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByText("无权查看通知，请确认当前登录状态。");
  expect(screen.queryByText(item.title)).toBeNull();
  expect(screen.queryByText(item.body)).toBeNull();
  expect(screen.queryByRole("button", { name: "标为已读" })).toBeNull();
  expect(screen.queryByRole("button", { name: "平台授权" })).toBeNull();
  denied = false;
  await userEvent.click(screen.getByRole("button", { name: "重试通知列表" }));
  expect(await screen.findByText(item.title)).toBeVisible();
});

function reconnect() {
  const source = BrowserEventSource.instances.at(-1);
  if (!source) throw new Error("没有事件连接");
  act(() => {
    source.onerror?.(new Event("error"));
    source.onopen?.(new Event("open"));
  });
}

it("重连时列表被拒绝，关闭详情，切回原筛选也不展示缓存", async () => {
  let denied = false;
  let reads = 0;
  server.use(
    http.get(api, () => {
      reads++;
      return denied ? HttpResponse.json({}, { status: 403 }) : page([item]);
    }),
    http.get(api + "/" + id, () => HttpResponse.json(item)),
  );
  open();
  await screen.findByText(item.title);
  const filters = within(screen.getByRole("group", { name: "筛选通知" }));
  await userEvent.click(filters.getByRole("button", { name: "未读" }));
  await userEvent.click(await screen.findByRole("button", { name: item.title }));
  await within(await screen.findByRole("dialog")).findByText(item.body);
  denied = true;
  reconnect();
  await screen.findByText("无权查看通知，请确认当前登录状态。");
  expect(screen.queryByRole("dialog")).toBeNull();
  const before = reads;
  await userEvent.click(filters.getByRole("button", { name: "全部" }));
  await waitFor(() => expect(reads).toBeGreaterThan(before));
  expect(await screen.findByText("无权查看通知，请确认当前登录状态。")).toBeVisible();
  expect(screen.queryByText(item.title)).toBeNull();
  expect(screen.queryByRole("button", { name: "标为已读" })).toBeNull();
});

it("已有通知详情刷新遇到 503 保留上次结果与重试，明确拒绝后隐藏正文", async () => {
  let status = 200;
  server.use(
    http.get(api, () => page([item])),
    http.get(api + "/" + id, () =>
      status === 200 ? HttpResponse.json(item) : HttpResponse.json({}, { status }),
    ),
  );
  open();
  await userEvent.click(await screen.findByRole("button", { name: item.title }));
  const dialog = within(await screen.findByRole("dialog"));
  await dialog.findByText(item.body);
  status = 503;
  reconnect();
  const retry = await dialog.findByRole("button", { name: "重试通知详情" });
  expect(dialog.getByText(item.body)).toBeVisible();
  expect(dialog.getByText("· 上次结果")).toBeVisible();
  status = 403;
  await userEvent.click(retry);
  await dialog.findByText("无权查看通知，请确认当前登录状态。");
  expect(dialog.queryByText(item.body)).toBeNull();
});

it.each([403, 404])(
  "详情返回 %i 后撤下原文和过期操作，关闭及切换筛选后仍受保护，成功重查后恢复",
  async (status) => {
    let result = 200;
    const user = userEvent.setup();
    server.use(
      http.get(api, () => page([item])),
      http.get(api + "/" + id, () =>
        result === 200 ? HttpResponse.json(item) : HttpResponse.json({}, { status: result }),
      ),
    );
    open();
    await user.click(await screen.findByRole("button", { name: item.title }));
    const dialog = within(await screen.findByRole("dialog"));
    await dialog.findByText(item.body);
    result = status;
    reconnect();
    await dialog.findByText(
      status === 403 ? "无权查看通知，请确认当前登录状态。" : "通知已不存在，请刷新列表。",
    );
    expect(dialog.queryByText(item.body)).toBeNull();
    expect(dialog.queryByRole("button", { name: "平台授权" })).toBeNull();
    result = 503;
    await user.click(dialog.getByRole("button", { name: "重试通知详情" }));
    expect(await dialog.findByText("通知详情读取失败")).toBeVisible();
    expect(dialog.queryByText(item.body)).toBeNull();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const filters = within(screen.getByRole("group", { name: "筛选通知" }));
    await user.click(filters.getByRole("button", { name: "未读" }));
    const retry = await screen.findByRole("button", { name: "重新核验通知" });
    expect(screen.queryByText(item.body)).toBeNull();
    expect(screen.queryByText(item.title)).toBeNull();
    expect(screen.queryByRole("button", { name: "平台授权" })).toBeNull();
    expect(screen.queryByRole("button", { name: "标为已读" })).toBeNull();
    result = 200;
    await user.click(retry);
    const again = within(await screen.findByRole("dialog"));
    expect(await again.findByRole("button", { name: "平台授权" })).toBeVisible();
    await user.keyboard("{Escape}");
    expect(await screen.findByRole("button", { name: item.title })).toBeVisible();
    expect(screen.getByRole("button", { name: "标为已读" })).toBeVisible();
  },
);

it("详情返回来源已隐藏，列表不能再打开旧任务，其他通知仍可定位", async () => {
  const user = userEvent.setup();
  const task = { ...item, target: "task", object_id: taskFixture.id } satisfies Notice;
  const other = { ...item, id: id.slice(0, -1) + "2", title: "另一条通知" };
  server.use(
    http.get(api, () => page([task, other])),
    http.get(api + "/" + id, () => HttpResponse.json({ ...task, object_id: null })),
  );
  open();
  expect(await screen.findByRole("link", { name: "任务详情" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: item.title }));
  const dialog = within(await screen.findByRole("dialog"));
  await dialog.findByText(item.body);
  expect(dialog.queryByRole("link")).toBeNull();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.queryByRole("link", { name: "任务详情" })).toBeNull();
  expect(screen.getByRole("button", { name: "平台授权" })).toBeVisible();
});

it("通知列表刷新收到 401 时回到登录页，不保留历史正文与操作", async () => {
  let expired = false;
  server.use(
    http.get("*/api/v1/session", () =>
      HttpResponse.json({
        ...sessionFixture,
        authenticated: !expired,
        password_required: expired,
      }),
    ),
    http.get(api, () => (expired ? HttpResponse.json({}, { status: 401 }) : page([item]))),
  );
  open();
  await screen.findByText(item.title);
  expired = true;
  await userEvent.click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByRole("button", { name: "进入 FinIntel" });
  expect(screen.queryByText(item.body)).toBeNull();
  expect(screen.queryByRole("button", { name: "标为已读" })).toBeNull();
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
  ["PIPELINE_AUDIO_INPUT_FAILED", "录制诊断"],
  ["PIPELINE_TASK_MISSING", "AI 处理进度"],
  ["EDITORIAL_SUMMARY", "查看场次正文"],
  ["EDITORIAL_TIMELINE", "查看场次正文"],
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
  const inbox = within(await screen.findByRole("region", { name: "站内通知" }));
  await user.click(await inbox.findByRole("link", { name: label }));
  if (reason.startsWith("EDITORIAL_")) {
    expect(await screen.findByText("本场未录制", {}, { timeout: 5000 })).toBeVisible();
    expect(window.location.pathname).toBe("/live/" + session.id);
    expect(window.history.state).toHaveProperty("usr", {
      noticeSession: session.id,
      livePanel: reason === "EDITORIAL_SUMMARY" ? "总结" : "时间轴",
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    return;
  }
  const dialog = await screen.findByRole("dialog", { name: label }, { timeout: 5000 });
  expect(dialog).toBeVisible();
  if (label === "录制诊断") {
    expect(dialog).toHaveTextContent("尚未创建录制");
    expect(dialog).toHaveTextContent("场次检测时间 " + formatBeijingTime(item.created_at));
    expect(dialog).toHaveTextContent("平台状态 直播中");
    expect(dialog).not.toHaveTextContent("停录原因");
  }
});

it("批量已读只保留仍可见且版本未变的未读项，切页切范围不恢复旧选择", () => {
  const second = { ...item, id: taskFixture.id };
  const read = { ...item, id: "older", read_at: item.last_seen_at };
  const rows = [item, second, read];
  const { result, rerender } = renderHook(
    ({ scope, visible }) => useNotificationSelection(scope, visible),
    { initialProps: { scope: "active:0", visible: rows } },
  );
  act(() => result.current.selectPage());
  expect(result.current.selected).toEqual([item, second]);
  rerender({ scope: "active:0", visible: [{ ...item, revision: 2 }, second] });
  expect(result.current.selected).toEqual([second]);
  rerender({ scope: "active:0", visible: [item] });
  rerender({ scope: "active:0", visible: rows });
  expect(result.current.selected).toEqual([]);
  for (const scope of ["active:1", "all:0"]) {
    act(() => result.current.toggle(item));
    expect(result.current.selected).toEqual([item]);
    rerender({ scope, visible: rows });
    expect(result.current.selected).toEqual([]);
    rerender({ scope: "active:0", visible: rows });
    expect(result.current.selected).toEqual([]);
  }
});

it("全部已读明确当前筛选和跨页范围，键盘取消恢复焦点，确认前失去权限不能提交", async () => {
  const user = userEvent.setup();
  const readAll = vi.fn();
  const props = {
    group: createRef<HTMLDivElement>(),
    scopeLabel: "已解除",
    selected: 0,
    available: 0,
    selectPage: vi.fn(),
    clear: vi.fn(),
    readSelected: vi.fn(),
  };
  function Toolbar({ disabled }: { disabled: boolean }) {
    const [open, setOpen] = useState(false);
    return (
      <NotificationReadActions
        {...props}
        disabled={disabled || open}
        all={{
          batch: open ? { ...batch, mode: "all", filter: "resolved" } : undefined,
          start: () => setOpen(true),
          cancel: () => setOpen(false),
          confirm: readAll,
          canConfirm: !disabled,
        }}
      />
    );
  }
  const { rerender } = render(<Toolbar disabled={false} />);
  expect(screen.getByRole("button", { name: "批量已读" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "全选本页未读" })).toBeDisabled();
  const trigger = screen.getByRole("button", { name: "全部已读" });
  trigger.focus();
  await user.keyboard("{Enter}");
  const name = "确认全部已读";
  const dialog = await screen.findByRole("dialog", { name });
  expect(dialog).toHaveAccessibleDescription(/「已解除」.*所有页面.*尚未加载/);
  expect(dialog).toHaveTextContent("标为已读不会解除异常");
  await user.keyboard("{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
  await user.keyboard("{Enter}");
  rerender(<Toolbar disabled />);
  const confirm = within(await screen.findByRole("dialog", { name })).getByRole("button", { name });
  expect(confirm).toBeDisabled();
  await user.click(confirm);
  expect(readAll).not.toHaveBeenCalled();
});

const batchPath = api + "/read-batches";
const batch: ApiSchemas["NotificationReadBatch"] = {
  batch_id: "10000000-0000-4000-8000-000000000099",
  mode: "selected",
  filter: "active",
  status: "prepared",
  total: 2,
  updated: 0,
  already_read: 0,
  skipped_ids: [],
  expires_at: "2030-01-01T00:00:00Z",
};
const preparePath = batchPath + "/prepare";
const applyPath = batchPath + "/" + batch.batch_id + "/apply";
const receiptPath = batchPath + "/receipt";
const otherNotice = { ...item, id: taskFixture.id, title: "另一条待核对通知", revision: 7 };

it("混合已读、未读只提交所选版本，部分成功保留未处理项并同步铃铛和未解除", async () => {
  const user = userEvent.setup();
  const old = { ...item, id: batch.batch_id, title: "原本已读", read_at: item.last_seen_at };
  let rows = [item, otherNotice, old];
  const requests: Request[] = [];
  server.use(
    http.get(api, () => page(rows)),
    http.get(api + "/health", () =>
      HttpResponse.json(health({ unread: rows.filter((row) => !row.read_at).length })),
    ),
    http.post(preparePath, ({ request }) => {
      requests.push(request);
      return HttpResponse.json(batch);
    }),
    http.post(applyPath, ({ request }) => {
      requests.push(request);
      rows = [
        { ...item, read_at: item.last_seen_at, revision: 2 },
        { ...otherNotice, revision: 8 },
        old,
      ];
      return HttpResponse.json({
        ...batch,
        status: "applied",
        updated: 1,
        skipped_ids: [otherNotice.id],
      });
    }),
  );
  open("/notifications?filter=active");
  const inbox = within(await screen.findByRole("region", { name: "站内通知" }));
  const select = await inbox.findByRole("checkbox", { name: "选择通知：" + item.title });
  expect(screen.getByRole("checkbox", { name: "选择通知：" + old.title })).toBeDisabled();
  const submit = screen.getByRole("button", { name: "批量已读" });
  expect(submit).toBeDisabled();
  select.focus();
  await user.keyboard(" ");
  expect(screen.getByText("已选 1 条")).toBeVisible();
  expect(screen.getByRole("button", { name: "全部已读" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "取消选择" }));
  expect(select).not.toBeChecked();
  expect(submit).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "全选本页未读" }));
  expect(screen.getByText("已选 2 条")).toBeVisible();
  submit.focus();
  await user.keyboard("{Enter}{Enter}");
  await screen.findByText(/本次标为已读 1 条，原已读 0 条，未处理 1 条/);
  await user.click(screen.getByText("查看未处理项"));
  expect(screen.getByText("查看未处理项").closest("details")).toHaveTextContent(otherNotice.title);
  expect(requests).toHaveLength(2);
  const key = requests[0]?.headers.get("Idempotency-Key");
  expect(key).toBeTruthy();
  for (const request of requests) {
    expect(request.headers.get("Idempotency-Key")).toBe(key);
    expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
  }
  expect(await requests[0]?.json()).toEqual({
    mode: "selected",
    filter: "active",
    items: [
      { id, revision: 1 },
      { id: otherNotice.id, revision: 7 },
    ],
  });
  expect(await requests[1]?.text()).toBe("");
  expect(screen.getByText("已选 0 条")).toBeVisible();
  expect(
    screen.getByRole("link", { name: "通知中心，1 条未读，1 条未解除，1 条紧急" }),
  ).toBeVisible();
});

it("全部已读只冻结未读筛选所有页，丢失提交响应核实后保留新到和旧通知的新提醒", async () => {
  const user = userEvent.setup();
  const original = { ...batch, mode: "all", filter: "unread", total: 11 } as const;
  const requests: Request[] = [];
  const initial = Array.from({ length: 11 }, (_, i) => ({
    ...item,
    id: id.slice(0, -2) + String(i + 1).padStart(2, "0"),
    title: `原通知 ${i + 1}`,
  }));
  let rows = initial;
  const filters: (string | null)[] = [];
  server.use(
    http.get(api, ({ request }) => {
      const params = new URL(request.url).searchParams;
      filters.push(params.get("filter"));
      const offset = params.get("cursor") ? 10 : 0;
      return page(
        rows.slice(offset, offset + 10),
        rows.length,
        rows.length > offset + 10 ? "next" : null,
      );
    }),
    http.get(api + "/health", () => HttpResponse.json(health({ unread: rows.length }))),
    http.post(preparePath, ({ request }) => {
      requests.push(request);
      return HttpResponse.json(original);
    }),
    http.post(applyPath, ({ request }) => {
      requests.push(request);
      rows = [{ ...item, title: "原通知 1 的新提醒", revision: 2 }, otherNotice];
      return HttpResponse.error();
    }),
    http.get(receiptPath, ({ request }) => {
      requests.push(request);
      return HttpResponse.json({ ...original, status: "applied", updated: 10, skipped_ids: [id] });
    }),
  );
  open("/notifications?filter=unread");
  await user.click(await screen.findByRole("button", { name: "下一页" }));
  await screen.findByText("原通知 11");
  await user.click(screen.getByRole("button", { name: "全部已读" }));
  const dialog = await screen.findByRole("dialog", { name: "确认全部已读" });
  expect(dialog).toHaveAccessibleDescription(/「未读」.*所有页面/);
  const submit = within(dialog).getByRole("button", { name: "确认全部已读" });
  await waitFor(() => expect(submit).toBeEnabled());
  expect(dialog).toHaveAccessibleDescription(/已固定.*11 条未读通知/);
  expect(requests).toHaveLength(1);
  submit.focus();
  await user.keyboard("{Enter}");
  await screen.findByText(/本次标为已读 10 条，原已读 0 条，未处理 1 条/);
  expect(screen.getByRole("button", { name: "原通知 1 的新提醒" })).toBeVisible();
  expect(screen.getByText(otherNotice.title)).toBeVisible();
  expect(screen.getByText("筛选结果 2 条")).toBeVisible();
  await waitFor(() =>
    expect(
      screen.getByRole("group", { name: "通知已读操作" }).contains(document.activeElement),
    ).toBe(true),
  );
  expect(screen.queryByRole("navigation", { name: "分页" })).toBeNull();
  expect(
    screen.getByRole("link", { name: "通知中心，2 条未读，1 条未解除，1 条紧急" }),
  ).toBeVisible();
  expect(new Set(filters)).toEqual(new Set(["unread"]));
  expect(requests.map((r) => r.method)).toEqual(["POST", "POST", "GET"]);
  expect(await requests[0]?.json()).toEqual({ mode: "all", filter: "unread" });
  expect(new Set(requests.map((r) => r.headers.get("Idempotency-Key"))).size).toBe(1);
  expect(requests[2]?.headers.get("Idempotency-Key")).toBeTruthy();
  expect(requests[2]?.headers.has("X-CSRF-Token")).toBe(false);
});

it("冻结响应丢失且回执暂缺只核实，保留选择，找回批次后由用户继续原快照", async () => {
  const user = userEvent.setup();
  const calls: string[] = [];
  const keys = new Set<string | null>();
  let found = false;
  let applied = false;
  const record = (request: Request) => {
    calls.push(new URL(request.url).pathname.split("/").at(-1) ?? "");
    keys.add(request.headers.get("Idempotency-Key"));
  };
  server.use(
    http.get(api, () =>
      page(
        [item, otherNotice].map((row) =>
          applied ? { ...row, read_at: item.last_seen_at, revision: row.revision + 1 } : row,
        ),
      ),
    ),
    http.get(api + "/health", () => HttpResponse.json(health({ unread: applied ? 0 : 2 }))),
    http.post(preparePath, ({ request }) => {
      record(request);
      return HttpResponse.error();
    }),
    http.get(receiptPath, ({ request }) => {
      record(request);
      return found ? HttpResponse.json(batch) : HttpResponse.json({}, { status: 404 });
    }),
    http.post(applyPath, ({ request }) => {
      record(request);
      applied = true;
      return HttpResponse.json({ ...batch, status: "applied", updated: 1, already_read: 1 });
    }),
  );
  open("/notifications?filter=active");
  await user.click(await screen.findByRole("button", { name: "全选本页未读" }));
  await user.click(screen.getByRole("button", { name: "批量已读" }));
  const check = await screen.findByRole("button", { name: "核实结果" });
  expect(screen.getByText("已选 2 条")).toBeVisible();
  expect(screen.getByRole("button", { name: "批量已读" })).toBeDisabled();
  expect(
    screen.getByRole("link", { name: "通知中心，2 条未读，1 条未解除，1 条紧急" }),
  ).toBeVisible();
  expect(calls).toEqual(["prepare", "receipt"]);
  found = true;
  check.focus();
  await user.keyboard("{Enter}");
  const resume = await screen.findByRole("button", { name: "继续本次已读" });
  const toolbar = screen.getByRole("group", { name: "通知已读操作" });
  expect(toolbar).toHaveFocus();
  expect(calls).toEqual(["prepare", "receipt", "receipt"]);
  await user.dblClick(resume);
  await screen.findByText(/本次标为已读 1 条，原已读 1 条，未处理 0 条/);
  expect(toolbar).toHaveFocus();
  expect(calls).toEqual(["prepare", "receipt", "receipt", "apply"]);
  expect(keys.size).toBe(1);
  expect(keys.has(null)).toBe(false);
  expect(
    screen.getByRole("link", { name: "通知中心，0 条未读，1 条未解除，1 条紧急" }),
  ).toBeVisible();
});

it("批量已读冻结期间切换筛选，迟到的准备回执不能再提交，返回原范围也无选择", async () => {
  const user = userEvent.setup();
  let release = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const prepare = vi.fn();
  const apply = vi.fn();
  let listReads = 0;
  server.use(
    http.get(api, () => {
      listReads++;
      return page([item, otherNotice]);
    }),
    http.post(preparePath, async () => {
      prepare();
      await gate;
      return HttpResponse.json(batch);
    }),
    http.post(applyPath, () => {
      apply();
      return HttpResponse.json({ ...batch, status: "applied", updated: 2 });
    }),
  );
  open("/notifications?filter=active");
  await user.click(await screen.findByRole("button", { name: "全选本页未读" }));
  await user.click(screen.getByRole("button", { name: "批量已读" }));
  const filters = within(screen.getByRole("group", { name: "筛选通知" }));
  try {
    await waitFor(() => expect(prepare).toHaveBeenCalledTimes(1));
    await user.click(filters.getByRole("button", { name: "全部" }));
    await screen.findByText("已选 0 条");
  } finally {
    release();
  }
  await waitFor(() => expect(listReads).toBeGreaterThanOrEqual(3));
  await user.click(filters.getByRole("button", { name: "未解除" }));
  await screen.findByText("已选 0 条");
  expect(screen.getByRole("button", { name: "批量已读" })).toBeDisabled();
  expect(apply).not.toHaveBeenCalled();
});

it("批量写权限丢失保留选择，不错误清零，列表失权立即移除所有勾选和入口", async () => {
  let denied = false;
  const user = userEvent.setup();
  const read = vi.fn();
  server.use(
    http.get(api, () => (denied ? HttpResponse.json({}, { status: 403 }) : page([item]))),
    http.get(api + "/health", () => HttpResponse.json(health())),
    http.post(preparePath, () => {
      read();
      return HttpResponse.json({}, { status: 403 });
    }),
  );
  open();
  await user.click(await screen.findByRole("checkbox", { name: "选择通知：" + item.title }));
  await user.click(screen.getByRole("button", { name: "批量已读" }));
  await screen.findByText("无权更改通知状态，请检查当前登录状态。");
  expect(screen.getByText("已选 1 条")).toBeVisible();
  expect(
    screen.getByRole("link", { name: "通知中心，1 条未读，1 条未解除，1 条紧急" }),
  ).toBeVisible();
  expect(read).toHaveBeenCalledTimes(1);
  denied = true;
  await user.click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByText("无权查看通知，请确认当前登录状态。");
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "全部已读" })).toBeNull();
  expect(screen.queryByRole("button", { name: "核实结果" })).toBeNull();
});

it.each(["filter=invalid", "filter=active&filter=all", "filer=unread"])(
  "无效通知范围 %s 不得退回全部已读",
  async (query) => {
    const fetchList = vi.fn();
    server.use(
      http.get(api, () => {
        fetchList();
        return page([item]);
      }),
    );
    open("/notifications?" + query);
    await screen.findByText("通知筛选范围无效");
    expect(fetchList).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "全部已读" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "查看全部通知" }));
    await screen.findByRole("button", { name: "全部已读" });
    expect(fetchList).toHaveBeenCalledTimes(1);
  },
);

it("提交和核实都丢失后，人工查询仍校验原批次编号和总数，不接受同筛选错批次", async () => {
  const user = userEvent.setup();
  const result = { ...batch, mode: "all", status: "applied", updated: 2 };
  let checks = 0;
  const writes = vi.fn();
  server.use(
    http.get(api, () => page([item, otherNotice])),
    http.post(preparePath, () => HttpResponse.json({ ...batch, mode: "all" })),
    http.post(applyPath, () => {
      writes();
      return HttpResponse.error();
    }),
    http.get(receiptPath, () => {
      checks++;
      if (checks === 1) return HttpResponse.error();
      if (checks === 2) return HttpResponse.json({ ...result, batch_id: otherNotice.id });
      if (checks === 3) return HttpResponse.json({ ...result, total: 3, updated: 3 });
      return HttpResponse.json(result);
    }),
  );
  open("/notifications?filter=active");
  await user.click(await screen.findByRole("button", { name: "全部已读" }));
  const confirm = screen.getByRole("button", { name: "确认全部已读" });
  await waitFor(() => expect(confirm).toBeEnabled());
  await user.click(confirm);
  for (const expected of [1, 2, 3]) {
    const check = await screen.findByRole("button", { name: "核实结果" });
    expect(checks).toBe(expected);
    expect(screen.queryByText(/本次标为已读/)).toBeNull();
    await user.click(check);
  }
  await screen.findByText(/本次标为已读 2 条/);
  expect(checks).toBe(4);
  expect(writes).toHaveBeenCalledTimes(1);
});

it("旧会话在提交期间结束，响应丢失也不能用新会话核实原回执", async () => {
  let current = true;
  const receipt = vi.fn();
  server.use(
    http.post(preparePath, () => HttpResponse.json({ ...batch, mode: "all" })),
    http.post(applyPath, () => {
      current = false;
      return HttpResponse.error();
    }),
    http.get(receiptPath, () => {
      receipt();
      return HttpResponse.json(batch);
    }),
  );
  await expect(
    markNotificationsRead(
      { key: batch.batch_id, request: { mode: "all", filter: "active" }, step: "start" },
      "fixture",
      () => true,
      () => current,
    ),
  ).rejects.toBeInstanceOf(NoticeReadError);
  expect(current).toBe(false);
  expect(receipt).not.toHaveBeenCalled();
});

it("幂等键冲突不查询或继续另一批次，关闭后需重新确认全部已读范围", async () => {
  const user = userEvent.setup();
  const calls = vi.fn();
  const prepares = vi.fn();
  server.use(
    http.get(api, () => page([item])),
    http.post(preparePath, () => {
      prepares();
      if (prepares.mock.calls.length === 1) return HttpResponse.json({}, { status: 409 });
      return HttpResponse.json({ ...batch, mode: "all" });
    }),
    http.get(receiptPath, () => {
      calls();
      return HttpResponse.json(batch);
    }),
    http.post(applyPath, () => {
      calls();
      return HttpResponse.json(batch);
    }),
  );
  open("/notifications?filter=active");
  const prepare = await screen.findByRole("button", { name: "全部已读" });
  // 模拟禁用状态渲染前连续收到两次激活。
  act(() => {
    prepare.click();
    prepare.click();
  });
  await screen.findByText(/批次已过期或范围不符/);
  expect(prepares).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: "核实结果" })).toBeNull();
  expect(screen.queryByRole("button", { name: "继续本次已读" })).toBeNull();
  const close = screen.getByRole("button", { name: "关闭本次操作" });
  close.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("group", { name: "通知已读操作" })).toHaveFocus();
  await user.click(screen.getByRole("button", { name: "全部已读" }));
  expect(await screen.findByRole("dialog", { name: "确认全部已读" })).toHaveAccessibleDescription(
    /「未解除」/,
  );
  expect(calls).not.toHaveBeenCalled();
});

it("打开全部已读时固定范围，确认前另一标签新增和换版的提醒保持未读", async () => {
  const user = userEvent.setup();
  let rows = [item, otherNotice];
  const writes: Request[] = [];
  let frozen: Notice[] = [];
  server.use(
    http.get(api, () => page(rows)),
    http.get(api + "/health", () =>
      HttpResponse.json(health({ unread: rows.filter((row) => !row.read_at).length })),
    ),
    http.post(preparePath, ({ request }) => {
      writes.push(request);
      frozen = rows;
      return HttpResponse.json({ ...batch, mode: "all", total: frozen.length });
    }),
    http.post(applyPath, ({ request }) => {
      writes.push(request);
      const skipped_ids = frozen
        .filter((old) => !rows.some((row) => row.id === old.id && row.revision === old.revision))
        .map((old) => old.id);
      rows = rows.map((row) =>
        frozen.includes(row)
          ? { ...row, revision: row.revision + 1, read_at: item.last_seen_at }
          : row,
      );
      return HttpResponse.json({
        ...batch,
        mode: "all",
        status: "applied",
        total: frozen.length,
        updated: frozen.length - skipped_ids.length,
        skipped_ids,
      });
    }),
  );
  open("/notifications?filter=active");
  await user.click(await screen.findByRole("button", { name: "全部已读" }));
  const dialog = within(await screen.findByRole("dialog", { name: "确认全部已读" }));
  const confirm = dialog.getByRole("button", { name: "确认全部已读" });
  await waitFor(() => expect(confirm).toBeEnabled());
  expect(writes).toHaveLength(1);
  expect(dialog.getByText(/已固定.*2 条未读通知/)).toBeVisible();
  rows = [
    { ...item, revision: 2, title: "同一通知的新提醒" },
    otherNotice,
    { ...item, id: batch.batch_id, title: "新到提醒" },
  ];
  notificationUpdated();
  await screen.findByText("新到提醒");
  expect(dialog.getByText(/已固定.*2 条未读通知/)).toBeVisible();
  act(() => {
    confirm.click();
    confirm.click();
  });
  await screen.findByText(/本次标为已读/);
  expect(rows.filter((row) => !row.read_at).map((row) => row.id)).toEqual([
    item.id,
    batch.batch_id,
  ]);
  expect(writes).toHaveLength(2);
  expect(writes[0]?.headers.get("Idempotency-Key")).toBe(writes[1]?.headers.get("Idempotency-Key"));
  expect(
    screen.getByRole("link", { name: "通知中心，2 条未读，1 条未解除，1 条紧急" }),
  ).toBeVisible();
});

it("全部已读准备中取消，迟到回执不再弹窗或提交，再次发起只提交新批次", async () => {
  const user = userEvent.setup();
  let release = () => {};
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  const keys: (string | null)[] = [];
  const applied: (string | null)[] = [];
  server.use(
    http.get(api, () => page([item])),
    http.post(preparePath, async ({ request }) => {
      keys.push(request.headers.get("Idempotency-Key"));
      const first = keys.length === 1;
      if (first) await pending;
      return HttpResponse.json({
        ...batch,
        mode: "all",
        total: 1,
        batch_id: first ? otherNotice.id : batch.batch_id,
      });
    }),
    http.post(batchPath + "/:id/apply", ({ params, request }) => {
      applied.push(request.headers.get("Idempotency-Key"));
      return HttpResponse.json({
        ...batch,
        batch_id: params.id,
        mode: "all",
        status: "applied",
        total: 1,
        updated: 1,
      });
    }),
  );
  open("/notifications?filter=active");
  const trigger = await screen.findByRole("button", { name: "全部已读" });
  await user.click(trigger);
  try {
    await screen.findByText(/正在固定「未解除」/);
    expect(screen.getByRole("button", { name: "确认全部已读" })).toBeDisabled();
    await waitFor(() => expect(keys).toHaveLength(1));
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  } finally {
    release();
  }
  await waitFor(() => expect(trigger).toBeEnabled());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(applied).toEqual([]);
  await user.click(trigger);
  await screen.findByText(/已固定.*1 条未读通知/);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBeTruthy();
  expect(keys[0]).not.toBe(keys[1]);
  expect(applied).toEqual([]);
  await user.click(screen.getByRole("button", { name: "确认全部已读" }));
  await screen.findByText(/本次标为已读 1 条/);
  expect(applied).toEqual([keys[1]]);
});

it.each([
  ["零条", { total: 0 }, "此范围暂无未读通知，未作更改。"],
  ["过期", { expires_at: "2001-01-01T00:00:00Z" }, "本批次已失效，请取消后重新获取范围。"],
] as const)("全部已读冻结%s时不提交也不误报成功", async (_, changes, hint) => {
  const user = userEvent.setup();
  const apply = vi.fn();
  server.use(
    http.get(api, () => page([item])),
    http.post(preparePath, () => HttpResponse.json({ ...batch, mode: "all", ...changes })),
    http.post(applyPath, () => {
      apply();
      return HttpResponse.error();
    }),
  );
  open("/notifications?filter=active");
  const trigger = await screen.findByRole("button", { name: "全部已读" });
  await user.click(trigger);
  await screen.findByText(hint);
  const confirm = screen.getByRole("button", { name: "确认全部已读" });
  expect(confirm).toBeDisabled();
  await user.click(confirm);
  await user.click(screen.getByRole("button", { name: "取消" }));
  await waitFor(() => expect(trigger).toHaveFocus());
  expect(screen.queryByText(/本次标为已读/)).toBeNull();
  expect(apply).not.toHaveBeenCalled();
});

it.each(["切换筛选", "列表失权"])(
  "全部已读找回准备回执只允许人工确认，%s后旧批次作废",
  async (transition) => {
    const user = userEvent.setup();
    let denied = false;
    const requests: Request[] = [];
    const apply = vi.fn();
    server.use(
      http.get(api, ({ request }) => {
        if (denied) return HttpResponse.json({}, { status: 403 });
        return page(
          new URL(request.url).searchParams.get("filter") === "active"
            ? [item, otherNotice]
            : [otherNotice],
        );
      }),
      http.post(preparePath, ({ request }) => {
        requests.push(request);
        return HttpResponse.error();
      }),
      http.get(receiptPath, ({ request }) => {
        requests.push(request);
        return HttpResponse.json({ ...batch, mode: "all" });
      }),
      http.post(applyPath, () => {
        apply();
        return HttpResponse.error();
      }),
    );
    open("/notifications?filter=active");
    await user.click(await screen.findByRole("button", { name: "全部已读" }));
    await screen.findByText(/已固定「未解除」.*2 条未读通知/);
    expect(requests.map((req) => req.method)).toEqual(["POST", "GET"]);
    expect(requests[0]?.headers.get("Idempotency-Key")).toBe(
      requests[1]?.headers.get("Idempotency-Key"),
    );
    expect(screen.getByRole("button", { name: "确认全部已读" })).toBeEnabled();
    expect(apply).not.toHaveBeenCalled();
    if (transition === "列表失权") {
      denied = true;
      notificationUpdated();
      await screen.findByText("无权查看通知，请确认当前登录状态。");
    } else {
      act(() => {
        window.history.replaceState({}, "", "/notifications?filter=unread");
        window.dispatchEvent(new PopStateEvent("popstate"));
      });
      await screen.findByText("筛选结果 1 条");
    }
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.queryByRole("button", { name: "继续本次已读" })).toBeNull();
    expect(screen.queryByText(/本次标为已读/)).toBeNull();
    expect(apply).not.toHaveBeenCalled();
  },
);
