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
import { beforeAll, expect, it, vi } from "vitest";
import { App } from "../App";
import { canReopenTab } from "../stores/closedTabPath";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { readTaskFilters, taskFilterQuery, taskPageScope, useTaskToday } from "./taskFilters";
import { readViews } from "./taskViews";

// 先加载真实路由模块，避免把首次转换代码的时间计入界面交互等待。
beforeAll(async () => {
  await import("./TasksPage");
  await import("../components/ui/date-range-editor");
});

const session = "00000000-0000-4000-8000-000000000222";
const account = "12345678-0000-4000-8000-000000000333";
const version = "11111111-0000-4000-8000-000000000444";
const live = "/tasks?live_session_id=" + session + "&sequence=0";
const overview = "/tasks?from=overview&state=active";

function openTasks(url: string, paged = false) {
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/live-sessions/:id", () => HttpResponse.json({}, { status: 404 })),
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          {
            account_id: account,
            name: "测试博主",
            platform: "douyin",
            platform_nickname: "测试号",
          },
        ],
      }),
    ),
    http.get("*/api/v1/tasks", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      const ordinary = paged && !params.has("live_session_id");
      const next = params.has("cursor");
      return HttpResponse.json({
        items: ordinary ? [{ ...taskFixture, id: next ? "page-two" : "page-one" }] : [],
        total_count: ordinary ? 26 : 0,
        next_cursor: ordinary && !next ? "second" : null,
        summary: { active: 0, waiting: 0, attention: 0, partial: 0, completed_today: 0 },
      });
    }),
  );
  window.history.replaceState({}, "", url);
  render(<App />);
  return requests;
}

function go(url: string) {
  act(() => {
    window.history.pushState({}, "", url);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}

it("按北京时间将创建日期换算为 UTC 半开区间，近七天含今天，支持跨年、闰日和单端", () => {
  const day = "2026-01-01";
  expect(taskFilterQuery({ period: "today" }, day)).toEqual({
    created_from: "2025-12-31T16:00:00.000Z",
    created_before: "2026-01-01T16:00:00.000Z",
  });
  expect(taskFilterQuery({ period: "yesterday" }, day)).toEqual({
    created_from: "2025-12-30T16:00:00.000Z",
    created_before: "2025-12-31T16:00:00.000Z",
  });
  expect(taskFilterQuery({ period: "week" }, day)).toEqual({
    created_from: "2025-12-25T16:00:00.000Z",
    created_before: "2026-01-01T16:00:00.000Z",
  });
  expect(taskFilterQuery({ created_from: "2024-02-29", created_to: "2024-02-29" }, day)).toEqual({
    created_from: "2024-02-28T16:00:00.000Z",
    created_before: "2024-02-29T16:00:00.000Z",
  });
  expect(taskFilterQuery({ created_to: "2025-12-31" }, day)).toEqual({
    created_before: "2025-12-31T16:00:00.000Z",
  });
  expect(taskFilterQuery({ created_from: "2026-01-01" }, day)).toEqual({
    created_from: "2025-12-31T16:00:00.000Z",
  });
  expect(taskPageScope(["legacy"], {}, day)).toBe(JSON.stringify(["legacy"]));
  for (const filters of [{ period: "week" }, { focus: "completed_today" }] as const) {
    expect(taskPageScope([], filters, day)).not.toBe(taskPageScope([], filters, "2026-01-02"));
  }
});

it("跨北京零点、后台恢复均重新计算业务日期", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-31T15:59:59.900Z"));
  const clock = renderHook(() => useTaskToday());
  try {
    expect(clock.result.current).toBe("2026-12-31");
    act(() => {
      vi.advanceTimersByTime(100);
    });
    expect(clock.result.current).toBe("2027-01-01");
    vi.setSystemTime(new Date("2027-01-03T17:00:00Z"));
    fireEvent(window, new Event("pageshow"));
    expect(clock.result.current).toBe("2027-01-04");
  } finally {
    clock.unmount();
    vi.useRealTimers();
  }
});

it("拒绝篡改或冲突的条件，来源和普通标签都只恢复完整合法的高级筛选", () => {
  for (const invalid of [
    "focus=constructor",
    "focus=active&focus=partial",
    "period=today&period=today",
    "period=week&created_from=2026-04-01",
    "created_from=2025-02-29",
    "created_to=2026-2-1",
    "created_to=2026-02-27&created_from=2026-02-28",
    "platform=__proto__",
    "model_id=text",
    "billing_state=billed",
    "prompt_version_id=bad",
    "glossary_version_id=bad",
    "account_id=",
  ]) {
    expect(readTaskFilters(new URLSearchParams(invalid))).toBeNull();
    expect(canReopenTab(overview + "&" + invalid)).toBe(false);
    expect(canReopenTab(live + "&" + invalid)).toBe(false);
  }
  const valid =
    "&period=week&model_id=deepseek-flash&billing_state=unknown&focus=partial&account_id=" +
    account;
  expect(canReopenTab(live + valid)).toBe(true);
  expect(canReopenTab(overview + valid)).toBe(true);
  expect(canReopenTab("/tasks?created_before=2026-04-01")).toBe(false);
});

it.each([live, overview])("无效条件阻止查询，主动移除后保留来源和其他有效条件 %s", async (url) => {
  const requests = openTasks(url + "&focus=bad&billing_state=reserved&period=week");
  const list = within(await screen.findByTestId("tasks-page"));
  const remove = list.getByRole("button", { name: "移除无效范围" });
  expect(requests).toHaveLength(0);
  await userEvent.click(remove);
  await waitFor(() => expect(requests).toHaveLength(1));
  expect(location.pathname + location.search).toBe(url + "&billing_state=reserved&period=week");
  expect(requests[0]?.has("created_from")).toBe(true);
  expect(requests[0]?.get("billing_state")).toBe("reserved");
  expect(requests[0]?.has("focus")).toBe(false);
  if (url === live) expect(requests[0]?.get("sequence")).toBe("0");
  else expect(requests[0]?.has("states")).toBe(true);
});

it("更多筛选整组应用到单场分片，个人视图只保存基础项与相对日期，每项可独立清除", async () => {
  const requests = openTasks(live + "&focus=waiting");
  const user = userEvent.setup();
  const list = within(await screen.findByTestId("tasks-page"));
  await user.click(await list.findByRole("button", { name: "更多筛选" }));
  const menu = within(await screen.findByRole("dialog", { name: "更多筛选" }));
  await user.selectOptions(menu.getByRole("combobox", { name: /创建日期/ }), "week");
  await user.selectOptions(menu.getByRole("combobox", { name: "费用状态" }), "settled");
  await user.click(menu.getByText("平台、账号、模型与版本"));
  await menu.findByRole("option", { name: /测试博主/ });
  await user.selectOptions(menu.getByRole("combobox", { name: "直播平台" }), "douyin");
  await user.selectOptions(menu.getByRole("combobox", { name: "直播账号" }), account);
  await user.selectOptions(menu.getByRole("combobox", { name: "运行模型" }), "deepseek-flash");
  const apply = menu.getByRole("button", { name: "应用筛选" });
  fireEvent.change(menu.getByLabelText("提示词版本编号"), { target: { value: version + "a" } });
  expect(apply).toBeDisabled();
  expect(location.search).not.toContain(version);
  fireEvent.change(menu.getByLabelText("提示词版本编号"), { target: { value: version } });
  fireEvent.change(menu.getByLabelText("词库版本编号"), { target: { value: session } });
  await user.type(menu.getByLabelText("视图名称"), "最近");
  await user.click(menu.getByRole("button", { name: "保存视图" }));
  expect(readViews()).toEqual([
    { name: "最近", kind: "", state: "", grouped: "content", period: "week" },
  ]);
  expect(requests).toHaveLength(1);
  await user.click(apply);
  await waitFor(() => expect(requests).toHaveLength(2));
  expect(Object.fromEntries(requests[1] ?? [])).toMatchObject({
    live_session_id: session,
    sequence: "0",
    focus: "waiting",
    platform: "douyin",
    account_id: account,
    model_id: "deepseek-flash",
    billing_state: "settled",
    prompt_version_id: version,
    glossary_version_id: session,
  });
  expect(requests[1]?.get("created_from")).toMatch(/T16:00:00.000Z$/);
  expect(requests[1]?.get("created_before")).toMatch(/T16:00:00.000Z$/);
  expect(canReopenTab(location.pathname + location.search)).toBe(true);
  await user.click(list.getByRole("button", { name: "清除「创建于 近七天」筛选" }));
  await waitFor(() => expect(requests.at(-1)?.has("created_from")).toBe(false));
  expect(requests.at(-1)?.get("focus")).toBe("waiting");
  await user.click(list.getByRole("button", { name: "清除「摘要 等待中」筛选" }));
  await waitFor(() => expect(requests.at(-1)?.has("focus")).toBe(false));
  expect(requests.at(-1)?.get("account_id")).toBe(account);
  await user.click(list.getByRole("button", { name: "清除筛选" }));
  expect(location.pathname + location.search).toBe(live);
});

it("自定义日期只保存为当前条件，旧视图保留绝对日期，相对视图替换日期，不污染总览来源", async () => {
  const base = { kind: "", state: "", grouped: true };
  localStorage.setItem(
    "finintel.tasks.views.v1",
    JSON.stringify([
      { ...base, name: "旧版" },
      { ...base, name: "昨日", period: "yesterday" },
      { ...base, name: "未知", period: "all" },
      { ...base, name: "夹带", focus: "active" },
    ]),
  );
  expect(readViews().map((v) => v.name)).toEqual(["旧版", "昨日"]);
  const requests = openTasks("/tasks?billing_state=unknown&focus=attention");
  const user = userEvent.setup();
  const list = within(await screen.findByTestId("tasks-page"));
  async function openFilters() {
    await user.click(await list.findByRole("button", { name: "更多筛选" }));
    return within(await screen.findByRole("dialog", { name: "更多筛选" }));
  }
  const menu = await openFilters();
  await user.selectOptions(menu.getByRole("combobox", { name: /创建日期/ }), "custom");
  expect(menu.getByRole("button", { name: "应用筛选" })).toBeDisabled();
  await user.click(menu.getByRole("button", { name: /选择任务创建日期/ }));
  await screen.findByLabelText("开始日期", {}, { timeout: 4000 });
  const calendar = within(screen.getByRole("dialog", { name: "选择任务创建日期" }));
  fireEvent.change(calendar.getByLabelText("开始日期"), {
    target: { value: "2024-02-29" },
  });
  fireEvent.change(calendar.getByLabelText("结束日期"), { target: { value: "2024-03-02" } });
  await user.click(calendar.getByRole("button", { name: "应用" }));
  await user.type(menu.getByLabelText("视图名称"), "自定义");
  await user.click(menu.getByRole("button", { name: "保存视图" }));
  expect(readViews().at(-1)).toEqual({ ...base, grouped: "content", name: "自定义" });
  await user.click(menu.getByRole("button", { name: "应用筛选" }));
  await waitFor(() =>
    expect(requests.at(-1)?.get("created_before")).toBe("2024-03-02T16:00:00.000Z"),
  );
  expect(requests.at(-1)?.get("created_from")).toBe("2024-02-28T16:00:00.000Z");
  await user.click((await openFilters()).getByRole("button", { name: "应用视图 旧版" }));
  expect(location.search).toContain("created_to=2024-03-02");
  await user.click((await openFilters()).getByRole("button", { name: "应用视图 昨日" }));
  expect(location.search).not.toContain("created_to");
  expect(location.search).toContain("period=yesterday");
  go(overview + "&period=today&focus=waiting");
  await waitFor(() => expect(requests.at(-1)?.get("focus")).toBe("waiting"));
  expect(requests.at(-1)?.has("billing_state")).toBe(false);
  await user.click(await list.findByRole("button", { name: "恢复之前的筛选" }));
  expect(Object.fromEntries(new URLSearchParams(location.search))).toEqual({
    billing_state: "unknown",
    focus: "attention",
    period: "yesterday",
  });
});

it("普通视图恢复高级条件与页码，跨北京零点刷新时只请求新区间第一页", async () => {
  const now = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-12-31T15:50:00Z"));
  try {
    const requests = openTasks("/tasks?focus=active&period=today&platform=douyin", true);
    const user = userEvent.setup();
    const list = within(await screen.findByTestId("tasks-page"));
    await user.click(await list.findByRole("button", { name: "下一页" }));
    await waitFor(() =>
      expect(list.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 2 / 2 页"),
    );
    expect(requests.at(-1)?.get("cursor")).toBe("second");
    expect(requests.at(-1)?.get("created_from")).toBe("2026-12-30T16:00:00.000Z");
    go(live);
    await waitFor(() => expect(requests.at(-1)?.get("sequence")).toBe("0"));
    expect(requests.at(-1)?.has("focus")).toBe(false);
    expect(requests.at(-1)?.has("created_from")).toBe(false);
    await user.click(await list.findByRole("button", { name: "恢复之前的筛选" }));
    expect(list.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 2 / 2 页");
    const before = requests.length;
    now.mockReturnValue(Date.parse("2026-12-31T16:10:00Z"));
    fireEvent(window, new Event("pageshow"));
    await waitFor(() => expect(requests).toHaveLength(before + 1));
    expect(requests.at(-1)?.has("cursor")).toBe(false);
    expect(Object.fromEntries(requests.at(-1) ?? [])).toMatchObject({
      created_from: "2026-12-31T16:00:00.000Z",
      created_before: "2027-01-01T16:00:00.000Z",
      focus: "active",
      platform: "douyin",
    });
    await waitFor(() =>
      expect(list.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 1 / 2 页"),
    );
  } finally {
    now.mockRestore();
  }
});

it("平铺排序按服务端范围生效，切换不复用原游标，耗时为零仍能查看", async () => {
  const requests: URLSearchParams[] = [];
  const user = userEvent.setup();
  openTasks("/tasks?period=week");
  server.use(
    http.get("*/api/v1/tasks", ({ request }) => {
      const query = new URL(request.url).searchParams;
      requests.push(query);
      const sort = query.get("sort");
      return HttpResponse.json({
        items: [
          {
            ...taskFixture,
            id: query.has("cursor") ? "next-item" : "old-item",
            duration_ms: query.has("cursor") ? 1500 : sort ? 0 : 800,
            attempt_no: 2,
          },
        ],
        total_count: 26,
        next_cursor: query.has("cursor") ? null : "page-2",
        summary: { active: 1, waiting: 0, attention: 0, partial: 0, completed_today: 0 },
        ...(sort && sort !== "cost" ? { sort } : {}),
      });
    }),
  );
  const list = within(await screen.findByTestId("tasks-page"));
  expect(list.queryByLabelText("平铺排序")).toBeNull();
  await user.click(list.getByRole("button", { name: "平铺" }));
  const selector = list.getByLabelText("平铺排序");
  expect(selector).toHaveValue("created");
  await user.selectOptions(selector, "duration");
  expect(await list.findByText("最近一次耗时 0 毫秒")).toBeVisible();
  await user.click(list.getByRole("button", { name: "下一页" }));
  expect(await list.findByText("最近一次耗时 1.5 秒")).toBeVisible();
  expect(requests.at(-1)?.get("cursor")).toBe("page-2");
  await user.selectOptions(selector, "state");
  expect(await list.findByText("最近一次耗时 0 毫秒")).toBeVisible();
  expect(requests.at(-1)?.get("sort")).toBe("state");
  expect(requests.at(-1)?.has("cursor")).toBe(false);
  await user.selectOptions(selector, "cost");
  expect(await list.findByText("无法核验当前排序")).toBeVisible();
  expect(list.queryByText("最近一次耗时 0 毫秒")).toBeNull();
  expect(list.queryByRole("navigation", { name: "分页" })).toBeNull();
  await user.click(list.getByRole("button", { name: "按内容" }));
  // 返回分组时默认排序仍可能在缓存内，先核对实际行，再换条件核对新请求。
  expect(await list.findByText("最近一次耗时 800 毫秒")).toBeVisible();
  expect(requests.every((q) => q.has("created_before"))).toBe(true);
  await user.selectOptions(list.getByLabelText("任务类型筛选"), "live_segment.asr");
  await waitFor(() => expect(requests.at(-1)?.get("kind")).toBe("live_segment.asr"));
  expect(requests.at(-1)?.has("sort")).toBe(false);
});

it.each([
  [live, "&state=partial&focus=partial"],
  [live, "&state=PARTIAL_SUCCESS"],
  [live, "&state=" + encodeURIComponent("部分完成")],
  [overview, "&focus=partial"],
])("旧状态链接 %s%s 精确限定待核验，保留来源及其他条件", async (url, legacy) => {
  const path = url + legacy + "&period=week&kind=live.summary";
  expect(canReopenTab(path)).toBe(true);
  const requests = openTasks(path);
  const bar = await screen.findByRole("region", { name: "任务状态统计" });
  expect(bar).not.toHaveTextContent("部分完成");
  const chip = screen.getByRole("button", { name: "清除「待核验」筛选" });
  expect(chip).toBeVisible();
  expect(within(bar).queryByText("待核验")).toBeNull();
  expect(requests.length).toBeGreaterThan(0);
  for (const query of requests) {
    expect(query.get("kind")).toBe("live.summary");
    expect(query.has("created_from")).toBe(true);
    if (url === overview) {
      expect(query.get("states")).toContain("RUNNING");
      expect(query.get("focus")).toBe("partial");
    } else {
      expect(query.get("state")).toBe("PARTIAL_SUCCESS");
      expect(query.has("focus")).toBe(false);
      expect(query.get("sequence")).toBe("0");
      expect(query.get("live_session_id")).toBe(session);
      expect(query.has("states")).toBe(false);
    }
  }
  await userEvent.click(chip);
  await waitFor(() => expect(requests.at(-1)?.has("focus")).toBe(false));
  await waitFor(() => expect(requests.at(-1)?.has("state")).toBe(false));
  expect(requests.at(-1)?.get("kind")).toBe("live.summary");
  if (url === overview) expect(requests.at(-1)?.get("states")).toContain("RUNNING");
  else expect(requests.at(-1)?.get("live_session_id")).toBe(session);
});

it("旧视图和高级条件不把待核验改为全量，五个主筛选保持不变", async () => {
  const user = userEvent.setup();
  localStorage.setItem(
    "finintel.tasks.views.v1",
    JSON.stringify([{ name: "旧版", kind: "live.summary", state: "partial", grouped: true }]),
  );
  expect(readViews()[0]?.state).toBe("PARTIAL_SUCCESS");
  const requests = openTasks(live + "&state=partial");
  const group = await screen.findByRole("group", { name: "状态筛选" });
  expect(within(group).getAllByRole("button")).toHaveLength(5);
  expect(within(group).queryByRole("button", { pressed: true })).toBeNull();
  await user.click(screen.getByRole("button", { name: "更多筛选" }));
  const menu = within(await screen.findByRole("dialog"));
  expect(menu.getByLabelText("任务状态")).toHaveValue("PARTIAL_SUCCESS");
  await user.click(menu.getByRole("button", { name: "应用视图 旧版" }));
  await waitFor(() => expect(requests.at(-1)?.get("kind")).toBe("live.summary"));
  for (const query of requests) {
    expect(query.get("state")).toBe("PARTIAL_SUCCESS");
    expect(query.get("live_session_id")).toBe(session);
    expect(query.get("sequence")).toBe("0");
  }
});

it("重复状态不能静默忽略待核验限制", async () => {
  const requests = openTasks(live + "&state=active&state=partial");
  expect(await screen.findByText("筛选条件无效，无法定位任务")).toBeVisible();
  expect(requests).toEqual([]);
});

it.each([
  ["pending", "直播积压"],
  ["reconciling", "直播待对账"],
  ["recovered", "直播已恢复"],
  ["history", "直播历史异常"],
  ["unresolved", "直播未恢复失败"],
  ["retries", "直播重试"],
])("直播计数 %s 只在本场本阶段精确查询，输入关键词继续求交集", async (metric, term) => {
  const path = live + "&kind=live_segment.asr&metric=" + metric;
  expect(canReopenTab(path)).toBe(true);
  const requests = openTasks(path);
  const chip = await screen.findByRole("button", { name: "清除「" + term + "」筛选" });
  await waitFor(() => expect(requests[0]?.get("q")).toBe(term));
  fireEvent.change(screen.getByLabelText("搜索任务"), { target: { value: "abc" } });
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe(term + " abc"));
  for (const request of requests) {
    expect(request.get("kind")).toBe("live_segment.asr");
    expect(request.get("live_session_id")).toBe(session);
    expect(request.get("sequence")).toBe("0");
    expect(request.has("states") || request.has("state") || request.has("metric")).toBe(false);
  }
  await userEvent.click(chip);
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("abc"));
  expect(requests.at(-1)?.get("live_session_id")).toBe(session);
});

it.each([
  ["metric=retries", "直播重试"],
  ["state=RUNNING", ""],
])("同场 %s 直接切换阶段隔离关键词和选字，主动改类型继续取交集", async (condition, term) => {
  const user = userEvent.setup();
  const path = live + "&" + condition + "&kind=";
  const requests = openTasks(path + "live_segment.asr");
  const old = await screen.findByLabelText("搜索任务");
  fireEvent.change(old, { target: { value: "原词" } });
  const keyword = [term, "原词"].filter(Boolean).join(" ");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe(keyword));
  await user.selectOptions(screen.getByLabelText("任务类型筛选"), "live_segment.correct");
  await waitFor(() => expect(requests.at(-1)?.get("kind")).toBe("live_segment.correct"));
  expect(requests.at(-1)?.get("q")).toBe(keyword);
  const composing = screen.getByLabelText("搜索任务");
  fireEvent.compositionStart(composing);
  fireEvent.change(composing, { target: { value: "xuan" } });
  const before = requests.length;
  go(path + "live.summary");
  await waitFor(() => expect(requests.at(-1)?.get("kind")).toBe("live.summary"));
  fireEvent.compositionEnd(composing, { target: { value: "选" } });
  expect(screen.getByLabelText("搜索任务")).toHaveValue("");
  expect(requests.slice(before).map((p) => p.get("q"))).toEqual([term || null]);
});

it.each([
  "kind=unknown.stage",
  "kind=live.summary&kind=live_segment.asr",
  "state=stale",
  "unrecovered=1",
  "state=failed&unrecovered=1&unrecovered=1",
])("直播计数拒绝损坏的条件 %s，主动移除后才查同场同指标", async (invalid) => {
  const requests = openTasks(live + "&metric=history&" + invalid);
  const remove = await screen.findByRole("button", { name: "移除无效范围" });
  expect(requests).toHaveLength(0);
  await userEvent.click(remove);
  await waitFor(() => expect(requests).toHaveLength(1));
  expect(Object.fromEntries(requests[0] ?? [])).toMatchObject({
    live_session_id: session,
    sequence: "0",
    q: "直播历史异常",
  });
  expect(requests[0]?.has("kind")).toBe(false);
  expect(requests[0]?.has("unrecovered")).toBe(false);
  expect(requests[0]?.get("states")).toBe(invalid.includes("state=failed") ? "FAILED" : null);
});

const otherSession = "f0000000-0000-4000-8000-000000000222";
function choice(id: string) {
  return {
    id,
    creator_name: "海风",
    platform_nickname: "海风财经",
    title: "午间复盘",
    platform: id === session ? "douyin" : "bilibili",
    session_state: "CLOSED",
    recording_state: "RECORDED",
    ai_state: "UNKNOWN",
    started_at: "2026-12-18T03:00:00Z",
    detected_at: "2026-12-18T03:00:00Z",
    ended_at: "2026-12-18T04:00:00Z",
    revision: 1,
  };
}

it("任务中心按博主搜索同名跨平台直播，选场、切换和移除均保留版本、状态、类型和任务关键词", async () => {
  const user = userEvent.setup();
  const requests = openTasks(
    "/tasks?state=failed&kind=live_segment.correct&prompt_version_id=" + version,
  );
  const searches: string[] = [];
  server.use(
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const params = new URL(request.url).searchParams;
      searches.push(params.get("q") ?? "");
      return HttpResponse.json({
        items: params.has("q") ? [choice(session), choice(otherSession)] : [choice(session)],
        next_cursor: null,
      });
    }),
    http.get("*/api/v1/live-sessions/:id", ({ params }) =>
      HttpResponse.json(choice(String(params.id))),
    ),
  );
  await user.type(await screen.findByLabelText("搜索任务"), "未采纳");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("未采纳"));
  expect(searches).toEqual([]);
  await user.click(screen.getByRole("button", { name: "选择直播" }));
  const dialog = within(await screen.findByRole("dialog", { name: "选择直播场次" }));
  await dialog.findByText("午间复盘");
  await user.type(dialog.getByLabelText("搜索直播场次"), "海风");
  expect(dialog.queryByText("午间复盘")).not.toBeInTheDocument();
  await user.click(await dialog.findByRole("button", { name: /午间复盘.*B站/ }));
  expect(searches.at(-1)).toBe("海风");
  const conditions = { kind: "live_segment.correct", prompt_version_id: version, q: "未采纳" };
  await waitFor(() =>
    expect(Object.fromEntries(requests.at(-1) ?? [])).toMatchObject({
      ...conditions,
      live_session_id: otherSession,
    }),
  );
  expect(requests.at(-1)?.get("states")).toContain("FAILED");
  expect(screen.queryByText("返回直播")).not.toBeInTheDocument();
  expect(canReopenTab(location.pathname + location.search)).toBe(true);
  expect(new URLSearchParams(location.search).has("q")).toBe(false);
  await user.click(screen.getByRole("button", { name: "切换场次" }));
  await user.click(await screen.findByRole("button", { name: /午间复盘.*抖音/ }));
  await waitFor(() =>
    expect(Object.fromEntries(requests.at(-1) ?? [])).toMatchObject({
      ...conditions,
      live_session_id: session,
    }),
  );
  // 改变关键词以覆盖移除场次后的实际请求，不依赖尚未过期的原查询缓存。
  await user.type(screen.getByLabelText("搜索任务"), "修改");
  conditions.q = "未采纳修改";
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe(conditions.q));
  await user.click(screen.getByRole("button", { name: "清除本场" }));
  await waitFor(() => expect(requests.at(-1)?.has("live_session_id")).toBe(false));
  expect(Object.fromEntries(requests.at(-1) ?? [])).toMatchObject(conditions);
  expect(requests.at(-1)?.get("states")).toContain("FAILED");
});

it("切换手选直播移除旧分片，续页失败可重试，不串入直播来源", async () => {
  const requests = openTasks(live + "&picked=1");
  const user = userEvent.setup();
  let fail = true;
  server.use(
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const next = new URL(request.url).searchParams.get("cursor");
      if (next && fail) return HttpResponse.json({ detail: "分页失败" }, { status: 400 });
      return HttpResponse.json({
        items: [choice(next ? otherSession : session)],
        next_cursor: next ? null : "next",
      });
    }),
  );
  await user.click(await screen.findByRole("button", { name: "切换场次" }));
  await user.click(await screen.findByRole("button", { name: "加载更多场次" }));
  const retry = await screen.findByRole("button", { name: "重试后续场次" });
  fail = false;
  await user.click(retry);
  await user.click(await screen.findByRole("button", { name: /午间复盘.*B站/ }));
  await waitFor(() => expect(requests.at(-1)?.get("live_session_id")).toBe(otherSession));
  expect(requests.at(-1)?.has("sequence")).toBe(false);
  go(live);
  expect(await screen.findByText("来自直播")).toBeVisible();
  expect(screen.queryByRole("button", { name: "切换场次" })).not.toBeInTheDocument();
});

it.each([
  "?picked=1",
  "?picked=0&live_session_id=" + session,
  "?picked=1&picked=1&live_session_id=" + session,
])("残缺或重复选场参数 %s 不能查全量", async (url) => {
  expect(canReopenTab("/tasks" + url)).toBe(false);
  const queries = openTasks("/tasks" + url);
  expect(await screen.findByText("移除无效范围")).toBeVisible();
  expect(queries).toHaveLength(0);
});

it("按平台和北京时间筛选发现日期，空结果与重复游标都不能改变当前任务范围", async () => {
  const user = userEvent.setup();
  const requests = openTasks("/tasks?platform=douyin&created_from=2026-12-25");
  const liveRequests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const params = new URL(request.url).searchParams;
      liveRequests.push(params);
      return HttpResponse.json({ items: [], next_cursor: params.has("from") ? "repeat" : null });
    }),
  );
  await user.click(await screen.findByRole("button", { name: "选择直播" }));
  expect(await screen.findByText(/没有匹配的直播/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: /选择直播发现日期/ }));
  const editor = within(await screen.findByRole("dialog", { name: "选择直播发现日期" }));
  fireEvent.change(await editor.findByLabelText("开始日期"), { target: { value: "2026-12-18" } });
  fireEvent.change(editor.getByLabelText("结束日期"), { target: { value: "2026-12-18" } });
  await user.click(editor.getByRole("button", { name: "应用" }));
  await user.click(await screen.findByRole("button", { name: "加载更多场次" }));
  expect(await screen.findByText(/分页位置重复/)).toBeVisible();
  expect(Object.fromEntries(liveRequests.at(-1) ?? [])).toMatchObject({
    platform: "douyin",
    from: "2026-12-17T16:00:00.000Z",
    to: "2026-12-18T16:00:00.000Z",
    cursor: "repeat",
  });
  await user.keyboard("{Escape}");
  expect(location.search).toBe("?platform=douyin&created_from=2026-12-25");
  expect(requests.every((p) => !p.has("live_session_id"))).toBe(true);
});
