import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";

import { App } from "../App";
import type { ApiSchemas } from "../api/client";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { BrowserEventSource } from "../test/setup";

const monitor: ApiSchemas["LiveMonitor"] = {
  account_id: "account-a",
  creator_id: "creator-a",
  name: "本地档案",
  platform_nickname: "午后观察",
  platform: "douyin",
  state: "LIVE",
  reason: null,
  checked_at: null,
  last_success_at: null,
  next_poll_at: null,
};

const session: ApiSchemas["LiveSession"] = {
  id: "session-a",
  avatar_account_id: monitor.account_id,
  creator_id: monitor.creator_id,
  content_id: "content-a",
  platform: monitor.platform,
  platform_nickname: "午后观察",
  title: "库存回顾",
  platform_state: "LIVE",
  session_state: "ACTIVE",
  recording_state: "RECORDING",
  ai_state: "UNKNOWN",
  started_at: null,
  ended_at: null,
  recorded_ms: 0,
  lag_ms: null,
  revision: 1,
  detected_at: "2026-12-24T07:01:00Z",
};

async function overview() {
  render(<App />);
  return within(await screen.findByTestId("overview-page", {}, { timeout: 5000 }));
}

it("只有一个已确认场次时页头直达详情，未知账号可独立核验", async () => {
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          monitor,
          { ...monitor, account_id: "b", creator_id: "b", state: "UNKNOWN", reason: "AUTH" },
        ],
      }),
    ),
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const items = new URL(request.url).searchParams.get("state") === "ACTIVE" ? [session] : [];
      return HttpResponse.json({ items, total_count: items.length, next_cursor: null });
    }),
  );
  const page = await overview();
  expect(await page.findByRole("link", { name: "进入直播" })).toHaveAttribute(
    "href",
    "/live/session-a",
  );
  expect(page.getByText(/午后观察（抖音）正在直播。.*1 个账号状态待确认/)).toBeVisible();
  expect(page.getByRole("link", { name: "检查监控" })).toHaveAttribute("href", "/live?monitor=b");
  expect(page.queryByText(/本地档案/)).toBeNull();
});

it("多个开播账号未关联场次时，页头定位在播区且不虚构详情", async () => {
  const user = userEvent.setup();
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          monitor,
          { ...monitor, account_id: "b", creator_id: "b", platform_nickname: "午间谈" },
        ],
      }),
    ),
  );
  const page = await overview();
  const jump = await page.findByRole("button", { name: "查看正在直播" });
  jump.focus();
  await user.keyboard("{Enter}");
  expect(page.getByRole("region", { name: "正在直播" })).toHaveFocus();
  expect(page.queryByRole("link", { name: "进入直播" })).toBeNull();
});

it("在播详情加载失败可单独重试，保留监控入口和其他面板", async () => {
  const user = userEvent.setup();
  let failed = false;
  server.use(
    http.get("*/api/v1/live-monitors", () => HttpResponse.json({ items: [monitor] })),
    http.get("*/api/v1/live-sessions", ({ request }) => {
      if (new URL(request.url).searchParams.get("limit") !== "100")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      if (failed) return HttpResponse.json({ items: [session], total_count: 1, next_cursor: null });
      failed = true;
      return new HttpResponse(null, { status: 400 });
    }),
  );
  const page = await overview();
  const retry = await page.findByRole("button", { name: "重试在播场次" });
  expect(page.queryByRole("link", { name: "进入直播" })).toBeNull();
  expect(page.getByRole("link", { name: /午后观察/ })).toHaveAttribute(
    "href",
    "/live?monitor=account-a",
  );
  expect(page.getByRole("region", { name: "近期直播" })).toBeVisible();
  await user.click(retry);
  expect(await page.findByRole("link", { name: "进入直播" })).toHaveAttribute(
    "href",
    "/live/session-a",
  );
});

it("没有在播时可跳到近期，筛选无匹配后一步清空并保留焦点", async () => {
  const user = userEvent.setup();
  const page = await overview();
  await page.findByText("暂无直播记录");
  await user.click(page.getByRole("button", { name: "查看近期直播" }));
  const feed = page.getByRole("region", { name: "近期直播" });
  expect(feed).toHaveFocus();
  await user.click(within(feed).getByRole("button", { name: "B站" }));
  await user.click(await within(feed).findByRole("button", { name: "清除筛选" }));
  expect(await within(feed).findByText("暂无直播记录")).toBeVisible();
  expect(within(feed).getByRole("button", { name: "全部平台" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(feed).toHaveFocus();
});

it("任务动态按实际处理阶段命名，分开引导授权、核账与自动重试", async () => {
  const items = [
    {
      ...taskFixture,
      id: "first",
      kind: "live.analysis",
      stage: "live.summary",
      state: "WAITING_AUTH",
      reason: "platform_authorization_required",
    },
    {
      ...taskFixture,
      id: "second",
      kind: "live.topics",
      state: "RETRY_WAITING",
      reason: "unknown_external_side_effect",
    },
    { ...taskFixture, id: "third", kind: "live_segment.asr", state: "RETRY_WAITING" },
  ];
  server.use(
    http.get("*/api/v1/tasks", () =>
      HttpResponse.json({ items, total_count: items.length, next_cursor: null }),
    ),
  );
  const page = await overview();
  const tasks = within(page.getByRole("region", { name: "任务动态" }));
  const auth = await tasks.findByRole("link", { name: /下播整场总结/ });
  expect(auth).toHaveAttribute("href", "/tasks/first");
  expect(auth).toHaveTextContent("平台授权面板");
  const uncertain = tasks.getByRole("link", { name: /实时主题时间轴/ });
  expect(uncertain).toHaveTextContent("确认前请勿重复提交");
  expect(uncertain).not.toHaveTextContent("最早重试");
  expect(tasks.getByRole("link", { name: /直播转写/ })).toHaveTextContent(
    "最早重试 2026/12/14 08:00:00",
  );
});

it.each(["监控", "场次"])("%s刷新失败后同时撤回总览页头和在播行的旧直达链接", async (source) => {
  let fail = false;
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      fail && source === "监控"
        ? new HttpResponse(null, { status: 503 })
        : HttpResponse.json({ items: [monitor] }),
    ),
    http.get("*/api/v1/live-sessions", ({ request }) => {
      if (new URL(request.url).searchParams.get("state") !== "ACTIVE")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      return fail && source === "场次"
        ? new HttpResponse(null, { status: 503 })
        : HttpResponse.json({ items: [session], total_count: 1, next_cursor: null });
    }),
  );
  const page = await overview();
  await page.findByRole("link", { name: "进入直播" });
  const active = within(page.getByRole("region", { name: "正在直播" }));
  expect(active.getByRole("link", { name: /库存回顾/ })).toHaveAttribute("href", "/live/session-a");
  fail = true;
  const stream = BrowserEventSource.instances.at(-1);
  if (!stream) throw new Error("未连接事件流");
  act(() => {
    stream.dispatchEvent(
      new MessageEvent("stream.reset", { data: JSON.stringify({ reason: "cursor_expired" }) }),
    );
  });
  await active.findByRole("button", { name: source === "场次" ? "重试在播场次" : "重试直播监控" });
  expect(page.queryByRole("link", { name: "进入直播" })).toBeNull();
  expect(active.queryByRole("link", { name: /库存回顾/ })).toBeNull();
  expect(active.getByRole("link", { name: /午后观察/ })).toHaveAttribute(
    "href",
    "/live?monitor=account-a",
  );
});

it("两个未知账号定位全部监控，旧接口缺开播账号时不凭同名直达", async () => {
  const { avatar_account_id, ...legacy } = session;
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          monitor,
          ...["b", "c"].map((account_id) => ({
            ...monitor,
            account_id,
            creator_id: account_id,
            state: "UNKNOWN",
          })),
        ],
      }),
    ),
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const items = new URL(request.url).searchParams.has("state") ? [legacy] : [];
      return HttpResponse.json({ items, total_count: items.length, next_cursor: null });
    }),
  );
  const page = await overview();
  expect(await page.findByRole("link", { name: "检查监控" })).toHaveAttribute(
    "href",
    "/live?monitor=all",
  );
  const active = within(page.getByRole("region", { name: "正在直播" }));
  expect(active.getByRole("link", { name: /午后观察/ })).toHaveAttribute(
    "href",
    "/live?monitor=" + String(avatar_account_id),
  );
  expect(page.queryByRole("link", { name: "进入直播" })).toBeNull();
});

it("在播分页重复游标时撤回未核实的直达，重试从首页重新读", async () => {
  const user = userEvent.setup();
  const cursors: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/live-monitors", () => HttpResponse.json({ items: [monitor] })),
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (params.get("state") !== "ACTIVE")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      cursors.push(params.get("cursor"));
      return HttpResponse.json({
        items: [session],
        total_count: 1,
        next_cursor: cursors.length <= 2 ? "repeat" : null,
      });
    }),
  );
  const page = await overview();
  const retry = await page.findByRole("button", { name: "重试在播场次" });
  expect(page.queryByRole("link", { name: "进入直播" })).toBeNull();
  expect(cursors).toEqual([null, "repeat"]);
  await user.click(retry);
  expect(await page.findByRole("link", { name: "进入直播" })).toHaveAttribute(
    "href",
    "/live/session-a",
  );
  expect(cursors).toEqual([null, "repeat", null]);
});
