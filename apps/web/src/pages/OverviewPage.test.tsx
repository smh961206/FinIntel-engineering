import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";

import { useLayoutStore } from "../stores/layoutStore";
import { canReopenTab } from "../stores/closedTabPath";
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

it("翻页后从在播行直达详情，页头保留固定副标题，未知账号可独立核验", async () => {
  const activeRequests: URLSearchParams[] = [];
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
      const params = new URL(request.url).searchParams;
      if (params.get("state") !== "ACTIVE")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      activeRequests.push(params);
      const more = !params.has("cursor");
      return HttpResponse.json({
        items: more ? [{ ...session, id: "finishing", session_state: "FINALIZING" }] : [session],
        total_count: 2,
        next_cursor: more ? "second" : null,
      });
    }),
  );
  const page = await overview();
  expect(await page.findByRole("link", { name: /库存回顾/ })).toHaveAttribute(
    "href",
    "/live/session-a",
  );
  expect(activeRequests.map((p) => Object.fromEntries(p))).toEqual([
    { limit: "100", state: "ACTIVE" },
    { limit: "100", state: "ACTIVE", cursor: "second" },
  ]);
  expect(page.getByText("查看在播场次、近期记录、任务和费用")).toBeVisible();
  expect(page.queryByText(/午后观察（抖音）正在直播/)).toBeNull();
  expect(page.queryByRole("link", { name: "进入直播" })).toBeNull();
  expect(page.getByRole("link", { name: "检查监控" })).toHaveAttribute(
    "title",
    "1 个账号状态待确认",
  );
  expect(page.getByRole("link", { name: "检查监控" })).toHaveAttribute("href", "/live?monitor=b");
  expect(page.queryByText(/本地档案/)).toBeNull();
});

it("多个开播账号未关联场次时，按行定位监控且不重复显示在播入口", async () => {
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
  const jump = await page.findByRole("link", { name: /午间谈/ });
  expect(jump).toHaveAttribute("href", "/live?monitor=b");
  expect(page.queryByRole("button", { name: "查看正在直播" })).toBeNull();
  expect(page.queryByRole("link", { name: "进入直播" })).toBeNull();
  jump.focus();
  await user.keyboard("{Enter}");
  expect(location.search).toBe("?monitor=b");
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
  expect(await page.findByRole("link", { name: /库存回顾/ })).toHaveAttribute(
    "href",
    "/live/session-a",
  );
});

it("没有在播时可跳到近期，筛选无匹配后一步清空并保留焦点", async () => {
  const user = userEvent.setup();
  const page = await overview();
  await page.findByText("暂无直播记录");
  expect(page.getByText("查看在播场次、近期记录、任务和费用")).toBeVisible();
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
    "最早重试 2026/12/14 08:00",
  );
});

it.each(["监控", "场次"])("%s刷新失败后撤回总览在播行的旧直达链接", async (source) => {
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
  await page.findByRole("link", { name: /库存回顾/ });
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
  expect(await page.findByRole("link", { name: /库存回顾/ })).toHaveAttribute(
    "href",
    "/live/session-a",
  );
  expect(cursors).toEqual([null, "repeat", null]);
});

it("发现日期按北京时间半开区间。保留平台和日期，移除范围后不带入上次搜索", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      return HttpResponse.json({
        items: [
          {
            ...session,
            title: "次日发现",
            started_at: "2024-02-28T15:59:00Z",
            detected_at: "2024-02-28T16:00:00Z",
          },
          {
            ...session,
            id: "other-site",
            platform: "bilibili",
            title: "其他平台",
            detected_at: "2024-02-28T16:00:00Z",
          },
          { ...session, id: "outside", title: "已过午夜", detected_at: "2024-02-29T16:00:00Z" },
        ],
        next_cursor: null,
      });
    }),
  );
  window.history.replaceState(
    {},
    "",
    "/live?from=overview&platform=douyin&start=2024-02-29&end=2024-02-29",
  );
  render(<App />);
  const source = within(await screen.findByRole("region", { name: "来自总览的直播范围" }));
  expect(source.getByText(/发现日期/)).toHaveTextContent("北京时间");
  const panel = within(await screen.findByRole("region", { name: "总览直播记录" }));
  expect(await panel.findByText("次日发现")).toBeVisible();
  expect(panel.queryByText("已过午夜")).toBeNull();
  expect(panel.queryByText("其他平台")).toBeNull();
  const expected = {
    platform: "douyin",
    from: "2024-02-28T16:00:00.000Z",
    to: "2024-02-29T16:00:00.000Z",
  };
  expect(Object.fromEntries(requests.at(-1) ?? [])).toMatchObject(expected);
  await user.type(panel.getByLabelText("搜索直播记录"), "复盘");
  await waitFor(() =>
    expect(Object.fromEntries(requests.at(-1) ?? [])).toMatchObject({ ...expected, q: "复盘" }),
  );
  expect(location.search).not.toContain(encodeURIComponent("复盘"));
  await user.click(source.getByRole("link", { name: "全部直播" }));
  const all = within(await screen.findByRole("region", { name: "全部直播记录" }));
  expect(all.getByLabelText("搜索直播记录")).toHaveValue("");
  expect(await all.findByText("其他平台")).toBeVisible();
  expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({ limit: "25" });
  await user.click(screen.getByRole("link", { name: "返回总览" }));
  expect(await screen.findByTestId("overview-page")).toBeVisible();
});

it.each([
  "start=2026-02-30",
  "start=2026-04-02&end=2026-04-01",
  "start=0000-12-31",
  "end=",
  "platform=all",
  "platform=douyin&platform=bilibili",
  "cursor=other",
  "from=overview",
  "monitor=all",
])("总览带入的无效范围 %s 不扩大到全部场次", async (tail) => {
  const path = "/live?from=overview&" + tail;
  expect(canReopenTab(path)).toBe(false);
  let calls = 0;
  server.use(
    http.get("*/api/v1/live-sessions", () => {
      calls++;
      return HttpResponse.json({ items: [], next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", path);
  render(<App />);
  expect(await screen.findByText("总览的直播范围无效")).toBeVisible();
  expect(screen.queryByLabelText("搜索直播记录")).toBeNull();
  expect(calls).toBe(0);
});

it("恢复总览范围只接受明确的平台、日期和标签内的筛选标记", () => {
  for (const suffix of ["", "&platform=bilibili", "&start=2024-02-29", "&end=2025-12-31&refined=1"])
    expect(canReopenTab("/live?from=overview" + suffix)).toBe(true);
});

const limited = "/live?from=overview&platform=douyin&start=2026-12-24";
const savedFilters = {
  search: "库存",
  monitor: "all",
  scope: null,
  collapsed: false,
  state: "ACTIVE",
};

it.each([
  { source: "/live?from=overview", snapshot: null, action: "查看全部直播" },
  {
    source: limited,
    snapshot: { source: "/live?from=overview", value: savedFilters },
    action: "仅按总览范围查看",
  },
  {
    source: limited,
    snapshot: {
      source: limited,
      value: {
        ...savedFilters,
        scope: { platform: "bilibili", name: "旧博主", creator_id: "old" },
      },
    },
    action: "仅按总览范围查看",
  },
  {
    source: limited,
    snapshot: { source: limited, value: { ...savedFilters, state: "invalid" } },
    action: "仅按总览范围查看",
  },
])(
  "筛选快照失效时先停止，用户确认后才重新查询 $source ($snapshot)",
  async ({ source, snapshot, action }) => {
    const user = userEvent.setup();
    const requests: URLSearchParams[] = [];
    server.use(
      http.get("*/api/v1/live-sessions", ({ request }) => {
        requests.push(new URL(request.url).searchParams);
        return HttpResponse.json({ items: [session], total_count: 1, next_cursor: null });
      }),
    );
    if (snapshot)
      useLayoutStore
        .getState()
        .setTabValue("/live", "live.overview.filters", JSON.stringify(snapshot));
    window.history.replaceState({}, "", source + "&refined=1");
    render(<App />);
    expect(await screen.findByText("此前的直播筛选已失效")).toBeVisible();
    expect(requests).toHaveLength(0);
    await user.click(screen.getByRole("link", { name: action }));
    expect(await screen.findByText(session.title ?? "")).toBeVisible();
    expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual(
      source === limited
        ? { limit: "25", platform: "douyin", from: "2026-12-23T16:00:00.000Z" }
        : { limit: "25" },
    );
  },
);

it("旧版单份快照及其页码可恢复，改动全部直播后后退和前进各自恢复，不把搜索词写入地址", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      const second = params.has("cursor");
      return HttpResponse.json({
        items: [
          {
            ...session,
            id: second ? "second" : "first",
            title: (params.get("q") ?? "全部") + (second ? "次页" : "首页"),
          },
        ],
        total_count: 26,
        next_cursor: second ? null : "new",
      });
    }),
  );
  const { setTabValue } = useLayoutStore.getState();
  setTabValue(
    "/live",
    "live.overview.filters",
    JSON.stringify({ source: limited, value: savedFilters }),
  );
  setTabValue(
    "/live",
    "live.overview.page",
    JSON.stringify({ scope: JSON.stringify(["库存", null, "ACTIVE", limited]), page: 1 }),
  );
  window.history.replaceState({}, "", limited + "&refined=1");
  render(<App />);
  await screen.findByText("库存次页");
  expect(requests.map((params) => params.get("cursor"))).toEqual([null, "new"]);
  const origin = within(screen.getByRole("region", { name: "来自总览的直播范围" }));
  await user.click(origin.getByRole("link", { name: "全部直播" }));
  await screen.findByText("全部首页");
  await user.type(screen.getByLabelText("搜索直播记录"), "另一场");
  await screen.findByText("另一场首页");
  expect(location.search).toBe("?from=overview&refined=1");
  act(() => window.history.back());
  await screen.findByText("库存次页");
  expect(screen.getByLabelText("搜索直播记录")).toHaveValue("库存");
  expect(location.pathname + location.search).toBe(limited + "&refined=1");
  act(() => window.history.forward());
  await screen.findByText("另一场首页");
  expect(screen.getByLabelText("搜索直播记录")).toHaveValue("另一场");
});

it.each([true, false])(
  "总览冷缓存用新游标恢复页码，人工滚动后不再抢位置，中断=%s",
  async (interrupted) => {
    const user = userEvent.setup();
    const cursors: (string | null)[] = [];
    let cold = false;
    let finish = () => {};
    const ready = new Promise<void>((resolve) => {
      finish = resolve;
    });
    server.use(
      http.get("*/api/v1/live-sessions", async ({ request }) => {
        const cursor = new URL(request.url).searchParams.get("cursor");
        cursors.push(cursor);
        if (cold && cursor) await ready;
        return HttpResponse.json({
          items: [
            { ...session, id: cursor ? "second" : "first", title: cursor ? "第二页" : "第一页" },
          ],
          total_count: 26,
          next_cursor: cursor ? null : cold ? "new" : "old",
        });
      }),
    );
    const first = render(<App />);
    await user.click(await screen.findByRole("button", { name: "下一页" }));
    await screen.findByText("第二页");
    first.unmount();
    cold = true;
    const page = await overview();
    await page.findByText("正在恢复之前的页码…");
    await waitFor(() => expect(cursors).toEqual([null, "old", null, "new"]));
    if (interrupted) fireEvent.wheel(window);
    finish();
    await waitFor(() => expect(page.queryByText("正在恢复之前的页码…")).toBeNull());
    if (interrupted)
      await waitFor(() => expect(page.getByRole("button", { name: "下一页" })).toBeEnabled());
    expect(await page.findByText(interrupted ? "第一页" : "第二页")).toBeVisible();
  },
);

it.each(["重复", "上限", "末页"])("总览页码补读遇到%s停止，并明确告知", async (reason) => {
  const cursors: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/live-sessions", ({ request }) => {
      cursors.push(new URL(request.url).searchParams.get("cursor"));
      return HttpResponse.json({
        items: [{ ...session, id: "id-" + String(cursors.length) }],
        total_count: 1000,
        next_cursor:
          reason === "重复" ? "repeat" : reason === "末页" ? null : String(cursors.length),
      });
    }),
  );
  useLayoutStore
    .getState()
    .setTabValue(
      "/",
      "overview.recent.page",
      JSON.stringify({ scope: JSON.stringify(["all", "", ""]), page: 35 }),
    );
  const page = await overview();
  await page.findByText(/原页暂时无法定位/);
  expect(cursors).toHaveLength(reason === "重复" ? 2 : reason === "末页" ? 1 : 10);
});

it("总览回到同一平台，换场后按新的在播排除项恢复第二页", async () => {
  const user = userEvent.setup();
  let current = "live-before";
  const pages: [string | null, string | null][] = [];
  server.use(
    http.get("*/api/v1/live-monitors", () => HttpResponse.json({ items: [monitor] })),
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (params.has("state"))
        return HttpResponse.json({
          items: [{ ...session, id: current }],
          total_count: 1,
          next_cursor: null,
        });
      const cursor = params.get("cursor");
      const excluded = params.get("exclude_id");
      if (cursor) pages.push([excluded, cursor]);
      return HttpResponse.json({
        items: [
          {
            ...session,
            id: cursor ? "past-2" : "past-1",
            title: (excluded ?? "pending") + (cursor ? "次页" : "首页"),
          },
        ],
        total_count: 26,
        next_cursor: cursor ? null : "next-" + String(excluded),
      });
    }),
  );
  useLayoutStore.getState().setTabValue("/", "overview.site", JSON.stringify("douyin"));
  const feed = within((await overview()).getByRole("region", { name: "近期直播" }));
  await feed.findByText("live-before首页");
  await user.click(feed.getByRole("button", { name: "下一页" }));
  await feed.findByText("live-before次页");
  await user.click(feed.getByRole("link", { name: "查看更多" }));
  const back = await screen.findByRole("link", { name: "返回总览" });
  current = "live-after";
  await user.click(back);
  const resumed = within(await screen.findByRole("region", { name: "近期直播" }));
  expect(await resumed.findByText("live-after次页")).toBeVisible();
  expect(resumed.getByRole("button", { name: "抖音" })).toHaveAttribute("aria-pressed", "true");
  expect(pages).toEqual([
    ["live-before", "next-live-before"],
    ["live-after", "next-live-after"],
  ]);
});

it("直播范围恢复失败保留已读取的场次，手动重试沿用平台和日期", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      const next = params.has("cursor");
      if (next && requests.length === 2) return new HttpResponse(null, { status: 404 });
      return HttpResponse.json({
        items: [{ ...session, id: next ? "after" : "before", title: next ? "重试成功" : "已读取" }],
        total_count: 26,
        next_cursor: next ? null : "continue",
      });
    }),
  );
  window.history.replaceState({}, "", limited);
  useLayoutStore
    .getState()
    .setTabValue(
      "/live",
      "live.overview.page",
      JSON.stringify([
        { source: limited, scope: JSON.stringify(["", null, "all", limited]), page: 1 },
      ]),
    );
  render(<App />);
  const retry = await screen.findByRole("button", { name: "重试加载" });
  expect(screen.getByText("已读取")).toBeVisible();
  expect(requests).toHaveLength(2);
  await user.click(retry);
  expect(await screen.findByText("重试成功")).toBeVisible();
  expect(requests.map((params) => params.get("cursor"))).toEqual([null, "continue", "continue"]);
  for (const params of requests)
    expect(Object.fromEntries(params)).toMatchObject({
      platform: "douyin",
      from: "2026-12-23T16:00:00.000Z",
    });
});

it("评测占满待处理预览时优先展示正式业务，保留全局计数", async () => {
  const rows = Array.from({ length: 5 }, (_, i) => ({
    ...taskFixture,
    id: "review" + String(i),
    state: "FAILED",
    kind: "prompt.test.reading",
  }));
  server.use(
    http.get("*/api/v1/tasks", ({ request }) => {
      const kinds = new URL(request.url).searchParams.get("kinds");
      return HttpResponse.json(
        kinds?.includes("live.summary")
          ? {
              items: [{ ...taskFixture, id: "business", state: "FAILED", kind: "live.summary" }],
              total_count: 1,
              next_cursor: null,
            }
          : {
              items: rows,
              summary: { active: 0, attention: 6 },
              total_count: 6,
              next_cursor: "more",
            },
      );
    }),
  );
  const page = await overview();
  const region = within(await page.findByRole("region", { name: "任务动态" }));
  expect(await region.findByRole("heading", { name: "业务任务" })).toBeVisible();
  expect(region.getByText("需要处理 · 6")).toBeVisible();
  expect(
    within(region.getByRole("list", { name: "提示词评测" })).getAllByRole("link"),
  ).toHaveLength(4);
  expect(within(region.getByRole("list", { name: "业务任务" })).getByRole("link")).toHaveAttribute(
    "href",
    "/tasks/business",
  );
});
