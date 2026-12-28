import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, expect, it, vi } from "vitest";
import { readViews, writeViews } from "./taskViews";
import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { canReopenTab } from "../stores/closedTabPath";
import { sessionTasksHref } from "./live/sessionTasks";

// 先加载真实路由模块，避免把首次转换代码的时间计入界面交互等待。
beforeAll(async () => {
  await import("./TasksPage");
});

const session = "00000000-0000-4000-8000-000000000222";

function intercept() {
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/live-sessions/:id", () => HttpResponse.json({}, { status: 404 })),
    http.get("*/api/v1/tasks", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      if (params.has("live_session_id")) {
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      }
      const next = params.has("cursor");
      return HttpResponse.json({
        items: [{ ...taskFixture, id: next ? "page-two" : "page-one", kind: "live.summary" }],
        total_count: 26,
        next_cursor: next ? null : "second",
      });
    }),
  );
  return requests;
}

function go(url: string) {
  act(() => {
    window.history.pushState({}, "", url);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}

it("复用任务标签时隔离来源和普通筛选，恢复原查询、缓存页码、视图及滚动位置", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/tasks?state=done&kind=live.summary");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await user.type(list.getByLabelText("搜索任务"), "盘后");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("盘后"));
  await user.click(await list.findByRole("button", { name: "平铺" }));
  await user.click(await list.findByRole("button", { name: "下一页" }));
  await waitFor(() =>
    expect(list.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 2 / 2 页"),
  );
  const workspace = document.getElementById("app-workspace");
  if (!workspace) throw new Error("缺少工作区");
  workspace.scrollTop = 210;
  fireEvent.scroll(workspace);
  const index = requests.length;
  go(sessionTasksHref(session, { sequence: 0 }));
  const restore = await list.findByRole("button", { name: "恢复之前的筛选" });
  expect(await list.findByText("当前筛选下没有任务")).toBeVisible();
  expect(requests.slice(index).map((q) => Object.fromEntries(q))).toEqual([
    { limit: "25", include_summary: "true", live_session_id: session, sequence: "0" },
  ]);
  expect(list.getByLabelText("搜索任务")).toHaveValue("");
  await user.click(list.getByRole("button", { name: "按类型" }));
  await user.type(list.getByLabelText("搜索任务"), "本场专用");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("本场专用"));
  await user.click(list.getByRole("button", { name: "清除筛选" }));
  expect(location.search).toBe("?live_session_id=" + session + "&sequence=0");
  workspace.scrollTop = 0;
  await user.click(restore);
  expect(location.search).toBe("?state=done&kind=live.summary");
  expect(list.getByLabelText("搜索任务")).toHaveValue("盘后");
  expect(list.getByRole("button", { name: "平铺" })).toHaveAttribute("aria-pressed", "true");
  expect(list.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 2 / 2 页");
  expect(list.getByRole("link")).toHaveAttribute("href", "/tasks/page-two");
  expect(workspace.scrollTop).toBe(210);
  expect(requests.slice(index).every((p) => p.get("live_session_id") === session)).toBe(true);
});

it("从无效分片返回可恢复原查询，未经选择不发送全量请求", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/tasks?state=failed&unrecovered=1");
  render(<App />);
  await screen.findByText(/当前只列出/);
  const count = requests.length;
  go("/tasks?sequence=1&return=https%3A%2F%2Fexample.org");
  await screen.findByRole("button", { name: "移除无效范围" });
  expect(requests.length).toBe(count);
  await user.click(screen.getByRole("button", { name: "恢复之前的筛选" }));
  expect(location.search).toBe("?state=failed&unrecovered=1");
  expect(await screen.findByText(/当前只列出/)).toBeVisible();
});

it("跨分片不继承搜索，显式清除分片、清除本场保留当前搜索，损坏的上次查询不可恢复", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  useLayoutStore
    .getState()
    .setTabValue(
      "/tasks",
      "tasks.previous",
      JSON.stringify({ state: "constructor", kind: "constructor", unrecovered: false }),
    );
  window.history.replaceState({}, "", sessionTasksHref(session, { sequence: 0 }));
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  expect(list.queryByRole("button", { name: "恢复之前的筛选" })).toBeNull();
  await user.type(list.getByLabelText("搜索任务"), "第零片");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("第零片"));
  go(sessionTasksHref(session, { sequence: 1 }));
  await waitFor(() => expect(requests.at(-1)?.get("sequence")).toBe("1"));
  expect(requests.at(-1)?.has("q")).toBe(false);
  await user.type(list.getByLabelText("搜索任务"), "新的条件");
  await user.click(list.getByRole("button", { name: "清除「分片 #1」筛选" }));
  expect(list.getByLabelText("搜索任务")).toHaveValue("新的条件");
  expect(location.search).toBe("?live_session_id=" + session);
  await user.click(list.getByRole("button", { name: "清除本场" }));
  expect(location.search).toBe("");
  expect(list.getByLabelText("搜索任务")).toHaveValue("新的条件");
  await waitFor(() =>
    expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({
      limit: "25",
      include_summary: "true",
      q: "新的条件",
    }),
  );
});

it.each([false, true])(
  "已刷新后按原筛选重新读取分页，中途开始操作则不抢位置，用户中断=%s",
  async (interrupted) => {
    const requests = intercept();
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/tasks?state=done");
    const before = render(<App />);
    await user.click(await screen.findByRole("button", { name: "下一页" }));
    await screen.findByText(/第 2 \/ 2 页/);
    go(sessionTasksHref(session));
    await screen.findByRole("button", { name: "恢复之前的筛选" });
    before.unmount();
    const index = requests.length;
    let finish = () => {};
    const barrier = new Promise<void>((resolve) => {
      finish = resolve;
    });
    server.use(
      http.get("*/api/v1/tasks", async ({ request }) => {
        const params = new URL(request.url).searchParams;
        requests.push(params);
        if (params.has("live_session_id"))
          return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
        const next = params.has("cursor");
        if (next) await barrier;
        return HttpResponse.json({
          items: [{ ...taskFixture, id: next ? "reloaded-second" : "reloaded-first" }],
          total_count: 26,
          next_cursor: next ? null : "new-cursor",
        });
      }),
    );
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "恢复之前的筛选" }));
    await waitFor(() => expect(requests.at(-1)?.get("cursor")).toBe("new-cursor"));
    expect(
      requests
        .slice(index)
        .filter((q) => !q.has("live_session_id"))
        .map((q) => q.get("states")),
    ).toEqual(["SUCCESS", "SUCCESS"]);
    if (interrupted) fireEvent.wheel(window);
    finish();
    const list = within(await screen.findByTestId("tasks-page"));
    await waitFor(() => expect(list.queryByText("正在恢复之前的页码…")).toBeNull());
    if (interrupted)
      await waitFor(() => expect(list.getByRole("button", { name: "下一页" })).toBeEnabled());
    await waitFor(() =>
      expect(list.getByRole("link")).toHaveAttribute(
        "href",
        interrupted ? "/tasks/reloaded-first" : "/tasks/reloaded-second",
      ),
    );
  },
);

it.each(["原行", "已移出", "已换筛选", "正在搜索", "主动滚动"])(
  "详情返回时只在原页恢复一次焦点，%s",
  async (scenario) => {
    const scope = JSON.stringify(["done", "", "", "", false, null]);
    const { setTabValue } = useLayoutStore.getState();
    setTabValue("/tasks", "tasks.page", JSON.stringify({ scope, page: 1 }));
    setTabValue(
      "/tasks",
      "tasks.returnRow",
      JSON.stringify({
        key: "tasks.page",
        scope: scenario === "已换筛选" ? "other" : scope,
        page: 1,
        id: "target",
        top: 0,
      }),
    );
    let release = () => {};
    const barrier = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.get("*/api/v1/tasks", async ({ request }) => {
        const second = new URL(request.url).searchParams.has("cursor");
        if (second) await barrier;
        return HttpResponse.json({
          items: [
            { ...taskFixture, id: second ? (scenario === "已移出" ? "other" : "target") : "first" },
          ],
          next_cursor: second ? null : "second",
          total_count: 26,
        });
      }),
    );
    window.history.replaceState({}, "", "/tasks?state=done");
    render(<App />);
    const list = within(await screen.findByTestId("tasks-page"));
    await list.findByText(/正在恢复之前的页码/);
    const search = list.getByLabelText("搜索任务");
    if (scenario === "正在搜索") search.focus();
    if (scenario === "主动滚动") fireEvent.wheel(window);
    release();
    const interrupted = scenario === "正在搜索" || scenario === "主动滚动";
    if (interrupted)
      await waitFor(() => expect(list.getByRole("button", { name: "下一页" })).toBeEnabled());
    else await list.findByText(/第 2 \/ 2 页/);
    const link = list.getByRole("link");
    expect(link).toHaveAttribute(
      "href",
      "/tasks/" + (interrupted ? "first" : scenario === "已移出" ? "other" : "target"),
    );
    if (scenario === "原行") expect(link).toHaveFocus();
    else expect(link).not.toHaveFocus();
    if (scenario === "正在搜索") expect(search).toHaveFocus();
    expect(useLayoutStore.getState().viewStates["/tasks"]?.values["tasks.returnRow"]).toBe("null");
  },
);

it.each([
  ["重复游标", 2],
  ["页数上限", 10],
] as const)("显式恢复遇到%s时停止续读，保留已取回的最后一页", async (reason, limit) => {
  const cursors: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/live-sessions/:id", () => HttpResponse.json({}, { status: 404 })),
    http.get("*/api/v1/tasks", ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (params.has("live_session_id"))
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      cursors.push(params.get("cursor"));
      return HttpResponse.json({
        items: [{ ...taskFixture, id: "row-" + String(cursors.length) }],
        total_count: 1000,
        next_cursor: reason === "重复游标" ? "repeat" : String(cursors.length),
      });
    }),
  );
  const { setTabValue } = useLayoutStore.getState();
  setTabValue(
    "/tasks",
    "tasks.previous",
    JSON.stringify({ state: "done", kind: "", unrecovered: false }),
  );
  setTabValue(
    "/tasks",
    "tasks.page",
    JSON.stringify({ scope: JSON.stringify(["done", "", "", "", false, null]), page: 35 }),
  );
  window.history.replaceState({}, "", sessionTasksHref(session));
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "恢复之前的筛选" }));
  const list = within(await screen.findByTestId("tasks-page"));
  await list.findByText(/原页暂时无法定位/);
  expect(cursors).toHaveLength(limit);
  expect(list.getByRole("link")).toHaveAttribute("href", "/tasks/row-" + String(limit));
  expect(list.getByRole("button", { name: "上一页" })).toBeEnabled();
});

const overviewTasks = "/tasks?from=overview&state=active";
const activeStates =
  "PENDING,QUEUED,RUNNING,WAITING_DEPENDENCY,WAITING_BUDGET,WAITING_AUTH,RETRY_WAITING";

it("总览查看全部不继承普通关键词、任务类型或分页，清除条件仅作用于进行中范围", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/tasks?state=done");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await user.selectOptions(list.getByLabelText("任务类型筛选"), "live.summary");
  fireEvent.change(list.getByLabelText("搜索任务"), { target: { value: "原关键词" } });
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("原关键词"));
  await user.click(await list.findByRole("button", { name: "下一页" }));
  await list.findByText(/第 2 \/ 2 页/);
  const index = requests.length;
  go(overviewTasks);
  await waitFor(() => expect(requests.length).toBeGreaterThan(index));
  expect(requests.slice(index).map((q) => Object.fromEntries(q))).toEqual([
    { limit: "25", include_summary: "true", states: activeStates },
  ]);
  expect(list.getByLabelText("任务类型筛选")).toHaveValue("");
  expect(list.getByLabelText("搜索任务")).toHaveValue("");
  expect(list.getByRole("link", { name: "返回总览" })).toHaveAttribute("href", "/");
  expect(list.queryByRole("button", { name: "清除筛选" })).toBeNull();
  await user.selectOptions(list.getByLabelText("任务类型筛选"), "live.topics");
  fireEvent.change(list.getByLabelText("搜索任务"), { target: { value: "一段临时文字" } });
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("一段临时文字"));
  expect(decodeURIComponent(location.search)).not.toContain("一段临时文字");
  await user.click(list.getByRole("button", { name: "清除筛选" }));
  expect(location.pathname + location.search).toBe(overviewTasks);
  expect(requests.slice(index).every((p) => p.get("states") === activeStates)).toBe(true);
  await user.click(list.getByRole("button", { name: "恢复之前的筛选" }));
  expect(location.search).toBe("?state=done&kind=live.summary");
  expect(list.getByLabelText("搜索任务")).toHaveValue("原关键词");
  expect(list.getByLabelText("任务类型筛选")).toHaveValue("live.summary");
  expect(await list.findByText(/第 2 \/ 2 页/)).toBeVisible();
});

it("从总览再次查看全部清空上次临时查询，显式移除进行中范围保留当前类型和搜索", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  window.history.replaceState({}, "", overviewTasks);
  const before = render(<App />);
  const input = () => screen.getByLabelText("搜索任务");
  await screen.findByTestId("tasks-page");
  fireEvent.change(input(), { target: { value: "上次查询" } });
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("上次查询"));
  before.unmount();
  render(<App />);
  await waitFor(() => expect(input()).toHaveValue("上次查询"));
  go(overviewTasks);
  await waitFor(() => expect(input()).toHaveValue(""));
  await user.selectOptions(screen.getByLabelText("任务类型筛选"), "live.topics");
  fireEvent.change(input(), { target: { value: "保留这次" } });
  await user.click(screen.getByRole("button", { name: "清除「进行中」筛选" }));
  await waitFor(() =>
    expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({
      limit: "25",
      include_summary: "true",
      kind: "live.topics",
      q: "保留这次",
    }),
  );
  expect(location.search).toBe("?kind=live.topics");
  expect(screen.getByRole("group", { name: "状态筛选" })).toBeVisible();
  expect(input()).toHaveValue("保留这次");
});

it.each([
  "&from=overview",
  "&state=active",
  "&live_session_id=" + session,
  "&unrecovered=1",
  "&kind=constructor",
  "&search=text",
])("总览来源参数冲突不会扩大查询 %s", async (extra) => {
  const requests = intercept();
  window.history.replaceState({}, "", overviewTasks + extra);
  render(<App />);
  await screen.findByRole("button", { name: "移除无效范围" });
  expect(requests).toHaveLength(0);
});

it("原有进行中链接保留普通筛选，来自总览的空结果仍可恢复原条件", async () => {
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/tasks", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
    }),
  );
  const user = userEvent.setup();
  const { setTabValue } = useLayoutStore.getState();
  setTabValue("/tasks", "tasks.kind", JSON.stringify("live.summary"));
  setTabValue("/tasks", "tasks.search", JSON.stringify("之前"));
  window.history.replaceState({}, "", "/tasks?state=active");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  expect(await list.findByText("没有匹配的任务")).toBeVisible();
  expect(list.getByRole("group", { name: "状态筛选" })).toBeVisible();
  expect(Object.fromEntries(requests[0] ?? [])).toEqual({
    limit: "25",
    include_summary: "true",
    states: activeStates,
    kind: "live.summary",
    q: "之前",
  });
  go(overviewTasks);
  expect(await list.findByText("当前筛选下没有任务")).toBeVisible();
  expect(list.getByRole("region", { name: "来自总览的进行中任务" })).toBeVisible();
  expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({
    limit: "25",
    include_summary: "true",
    states: activeStates,
  });
  await user.click(list.getByRole("button", { name: "恢复之前的筛选" }));
  expect(list.getByLabelText("搜索任务")).toHaveValue("之前");
  expect(list.getByLabelText("任务类型筛选")).toHaveValue("live.summary");
  expect(list.getByRole("group", { name: "状态筛选" })).toBeVisible();
});

it("个人视图仅保存筛选和布局，应用时保留当前场次、分片和关键词，恢复原普通查询", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/tasks?state=done&kind=live.summary");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await user.type(list.getByLabelText("搜索任务"), "原关键词");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("原关键词"));
  go(sessionTasksHref(session, { sequence: 0 }));
  await user.type(await list.findByLabelText("搜索任务"), "本场");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("本场"));
  const before = requests.length;
  const trigger = list.getByRole("button", { name: "更多筛选" });
  await user.click(trigger);
  const menu = within(await screen.findByRole("dialog", { name: "更多筛选" }));
  await user.selectOptions(menu.getByRole("combobox", { name: "任务状态" }), "unrecovered");
  await user.selectOptions(menu.getByRole("combobox", { name: "任务类型" }), "live_segment.asr");
  await user.click(menu.getByRole("button", { name: "平铺" }));
  await user.type(menu.getByLabelText("视图名称"), "查缺");
  await user.click(menu.getByRole("button", { name: "保存视图" }));
  expect(JSON.parse(localStorage.getItem("finintel.tasks.views.v1") ?? "[]")).toEqual([
    { name: "查缺", state: "unrecovered", kind: "live_segment.asr", grouped: false },
  ]);
  await user.keyboard("{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
  expect(requests).toHaveLength(before);
  await user.click(trigger);
  await user.click(await screen.findByRole("button", { name: "应用视图 查缺" }));
  await waitFor(() =>
    expect(requests.slice(before).map((p) => Object.fromEntries(p))).toEqual([
      {
        limit: "25",
        include_summary: "true",
        live_session_id: session,
        sequence: "0",
        q: "本场",
        kind: "live_segment.asr",
        states: "FAILED",
        unrecovered: "true",
      },
    ]),
  );
  expect(list.getByRole("button", { name: "平铺" })).toHaveAttribute("aria-pressed", "true");
  expect(list.getByLabelText("搜索任务")).toHaveValue("本场");
  await user.click(list.getByRole("button", { name: "恢复之前的筛选" }));
  expect(location.search).toBe("?state=done&kind=live.summary");
  expect(list.getByLabelText("搜索任务")).toHaveValue("原关键词");
  expect(list.getByRole("button", { name: "按内容" })).toHaveAttribute("aria-pressed", "true");
});

it("常用视图支持重命名、排序及确认删除，拒绝同名、未知选项和夹带的来源字段", async () => {
  intercept();
  const user = userEvent.setup();
  const valid = { name: "直播转写", state: "", kind: "live_segment.asr", grouped: true };
  const key = "finintel.tasks.views.v1";
  localStorage.setItem(
    key,
    JSON.stringify([
      valid,
      { ...valid, name: "带范围", live_session_id: session },
      { ...valid, name: "未知类型", kind: "not.real" },
      { ...valid, name: "未知状态", state: "force" },
    ]),
  );
  window.history.replaceState({}, "", "/tasks?state=failed");
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "更多筛选" }));
  const menu = within(await screen.findByRole("dialog", { name: "更多筛选" }));
  expect(menu.getAllByRole("button", { name: /应用视图/ })).toHaveLength(1);
  const input = menu.getByLabelText("视图名称");
  await user.type(input, "直播转写");
  await user.click(menu.getByRole("button", { name: "保存视图" }));
  expect(menu.getByRole("alert")).toHaveTextContent("已有同名视图");
  await user.clear(input);
  await user.type(input, "失败任务");
  await user.click(menu.getByRole("button", { name: "保存视图" }));
  await user.click(menu.getByRole("button", { name: "上移 失败任务" }));
  expect(menu.getAllByRole("button", { name: /应用视图/ })[0]).toHaveTextContent("失败任务");
  await user.click(menu.getByRole("button", { name: "改名 失败任务" }));
  expect(input).toHaveFocus();
  await user.clear(input);
  await user.type(input, "查错{Enter}");
  await user.click(menu.getByRole("button", { name: "删除 直播转写" }));
  await user.click(menu.getByRole("button", { name: "取消删除" }));
  expect(menu.getAllByRole("button", { name: /应用视图/ })).toHaveLength(2);
  await user.click(menu.getByRole("button", { name: "删除 直播转写" }));
  await user.click(menu.getByRole("button", { name: "确认删除" }));
  expect(JSON.parse(localStorage.getItem(key) ?? "[]")).toEqual([
    { name: "查错", state: "failed", kind: "", grouped: "content" },
  ]);
  expect(location.search).toBe("?state=failed");
});

it("总览强制保留进行中范围，允许通用视图，不允许冲突的失败视图", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  localStorage.setItem(
    "finintel.tasks.views.v1",
    JSON.stringify([
      { name: "直播转写", state: "", kind: "live_segment.asr", grouped: false },
      { name: "失败项", state: "failed", kind: "", grouped: true },
    ]),
  );
  window.history.replaceState({}, "", "/tasks?from=overview&state=active");
  render(<App />);
  await user.type(await screen.findByLabelText("搜索任务"), "关注");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("关注"));
  await user.click(screen.getByRole("button", { name: "更多筛选" }));
  expect(screen.getByRole("combobox", { name: "任务状态" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "应用视图 失败项" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "应用视图 直播转写" }));
  await waitFor(() => expect(requests.at(-1)?.get("kind")).toBe("live_segment.asr"));
  expect(requests.every((p) => p.get("states")?.includes("RUNNING"))).toBe(true);
  expect(requests.at(-1)?.get("q")).toBe("关注");
  expect(location.search).toContain("from=overview&state=active&search=1");
});

it("更多筛选精确查询等待授权并可取消，普通列表单独移除未恢复条件", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/tasks?state=failed&unrecovered=1");
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "清除「未恢复失败」筛选" }));
  expect(location.search).toBe("?state=failed");
  await user.click(screen.getByRole("button", { name: "更多筛选" }));
  await user.selectOptions(screen.getByRole("combobox", { name: "任务状态" }), "WAITING_AUTH");
  await user.click(screen.getByRole("button", { name: "应用筛选" }));
  await waitFor(() => expect(requests.at(-1)?.get("state")).toBe("WAITING_AUTH"));
  expect(requests.at(-1)?.has("unrecovered")).toBe(false);
  await user.click(screen.getByRole("button", { name: "清除「等待授权」筛选" }));
  await waitFor(() => expect(requests.at(-1)?.get("states")).toContain("RUNNING"));
});

it("个人视图不会覆盖其他窗口刚保存的条件，也不持久化不受支持的任务选项", () => {
  const current = { name: "常用", state: "active", kind: "live", grouped: true };
  expect(writeViews([], [current])).toBe("");
  expect(writeViews([], [])).toContain("其他窗口");
  expect(writeViews([current], [{ ...current, kind: "runtime.fake" }])).toContain("不可保存");
  expect(readViews()).toEqual([current]);
});

it("个人视图忽略损坏的缓存，存储不可用时明确提示失败", () => {
  localStorage.setItem("finintel.tasks.views.v1", "{");
  expect(readViews()).toEqual([]);
  const storage = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("denied");
  });
  try {
    expect(
      writeViews([], [{ name: "常用", state: "active", kind: "live", grouped: true }]),
    ).toContain("无法保存");
  } finally {
    storage.mockRestore();
  }
});

it("明确调整本场分片保留关键词、类型和状态，不在个人视图保存分片", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  server.use(
    http.get("*/api/v1/live-sessions/:id", () =>
      HttpResponse.json({
        id: session,
        platform: "douyin",
        session_state: "ACTIVE",
        recording_state: "RECORDING",
        title: "场次测试",
        detected_at: "2026-12-18T02:59:00Z",
      }),
    ),
  );
  window.history.replaceState(
    {},
    "",
    sessionTasksHref(session, {
      sequence: 12,
      kind: "live_segment.asr",
      state: "failed",
      unrecovered: true,
    }),
  );
  render(<App />);
  await screen.findByText("场次测试");
  const list = within(screen.getByTestId("tasks-page"));
  await user.type(list.getByLabelText("搜索任务"), "校对");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("校对"));
  const before = requests.length;
  const more = list.getByRole("button", { name: "更多筛选" });
  await user.click(more);
  const field = screen.getByRole("textbox", { name: "本场分片" });
  expect(field).toHaveValue("12");
  for (const raw of ["-1", "3.14", "1e3", "2147483648", "12a", " 0"]) {
    fireEvent.change(field, { target: { value: raw } });
    expect(field).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent("0～2147483647");
    expect(screen.getByRole("button", { name: "应用筛选" })).toBeDisabled();
  }
  await user.keyboard("{Escape}");
  await waitFor(() => expect(more).toHaveFocus());
  expect(requests).toHaveLength(before);
  await user.click(more);
  expect(screen.getByLabelText("本场分片")).toHaveValue("12");
  fireEvent.change(screen.getByLabelText("本场分片"), { target: { value: "0" } });
  await user.type(screen.getByLabelText("视图名称"), "失败转写");
  await user.click(screen.getByRole("button", { name: "保存视图" }));
  expect(JSON.parse(localStorage.getItem("finintel.tasks.views.v1") ?? "[]")).toEqual([
    { name: "失败转写", state: "unrecovered", kind: "live_segment.asr", grouped: "content" },
  ]);
  // 应用已有视图时，尚未确认的分片草稿不能覆盖当前分片。
  await user.click(screen.getByRole("button", { name: "应用视图 失败转写" }));
  expect(list.getByText("分片 #12")).toBeVisible();
  expect(new URLSearchParams(location.search).get("sequence")).toBe("12");
  await user.click(more);
  fireEvent.change(screen.getByLabelText("本场分片"), { target: { value: "0" } });
  await user.click(screen.getByRole("button", { name: "应用筛选" }));
  await waitFor(() => expect(requests.at(-1)?.get("sequence")).toBe("0"));
  expect(list.getByLabelText("搜索任务")).toHaveValue("校对");
  expect(list.getByText("分片 #0")).toBeVisible();
  await user.click(more);
  await user.click(screen.getByRole("button", { name: "清除分片" }));
  await user.click(screen.getByRole("button", { name: "应用筛选" }));
  await waitFor(() => expect(requests.at(-1)?.has("sequence")).toBe(false));
  expect(requests.slice(before).map((p) => p.get("sequence"))).toEqual(["0", null]);
  for (const p of requests.slice(before)) {
    expect(Object.fromEntries(p)).toMatchObject({
      q: "校对",
      live_session_id: session,
      kind: "live_segment.asr",
      states: "FAILED",
      unrecovered: "true",
    });
  }
});

it("无场次、未能核实场次时隐藏分片输入，超过服务端范围的旧址不恢复或扩大查询", async () => {
  const requests = intercept();
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "更多筛选" }));
  expect(screen.queryByLabelText("本场分片")).toBeNull();
  await user.keyboard("{Escape}");
  go(sessionTasksHref(session, { sequence: 0 }));
  await waitFor(() => expect(requests.at(-1)?.get("sequence")).toBe("0"));
  await user.click(await screen.findByRole("button", { name: "更多筛选" }));
  expect(screen.queryByLabelText("本场分片")).toBeNull();
  await user.keyboard("{Escape}");
  const before = requests.length;
  const unsupported = sessionTasksHref(session, { sequence: 2147483648 });
  expect(canReopenTab(unsupported)).toBe(false);
  go(unsupported);
  await screen.findByRole("button", { name: "移除无效范围" });
  expect(requests).toHaveLength(before);
  const upper = sessionTasksHref(session, { sequence: 2147483647 });
  expect(canReopenTab(upper)).toBe(true);
  go(upper);
  await waitFor(() => expect(requests.at(-1)?.get("sequence")).toBe("2147483647"));
});

it("响应场次不一致时不能使用其他场次的标题或分片入口", async () => {
  intercept();
  server.use(
    http.get("*/api/v1/live-sessions/:id", () =>
      HttpResponse.json({ id: "00000000-0000-4000-8000-000000000111", title: "其他场次" }),
    ),
  );
  window.history.replaceState({}, "", sessionTasksHref(session, { sequence: 12 }));
  const user = userEvent.setup();
  render(<App />);
  const origin = within(await screen.findByRole("region", { name: "来自直播的本场筛选" }));
  // getLive 拒绝不匹配的响应，等待应用完成两次退避重试。
  await origin.findByRole("button", { name: "重试本场直播信息" }, { timeout: 5000 });
  expect(screen.queryByText("其他场次")).toBeNull();
  await user.click(screen.getByRole("button", { name: "更多筛选" }));
  expect(screen.queryByLabelText("本场分片")).toBeNull();
});

it("切换直播分片时丢弃尚在选字中的旧查询", async () => {
  const requests = intercept();
  window.history.replaceState({}, "", sessionTasksHref(session, { sequence: 12 }));
  render(<App />);
  const old = await screen.findByLabelText("搜索任务");
  fireEvent.compositionStart(old);
  fireEvent.change(old, { target: { value: "shen" } });
  go(sessionTasksHref(session, { sequence: 0 }));
  const current = screen.getByLabelText("搜索任务");
  expect(current).not.toBe(old);
  fireEvent.compositionEnd(old, { target: { value: "申" } });
  expect(current).toHaveValue("");
  await waitFor(() => expect(requests.at(-1)?.get("sequence")).toBe("0"));
  expect(requests.some((p) => p.has("q"))).toBe(false);
});

it("服务端摘要跨页显示，点击聚焦与再次取消都保留场次、分片和起始日期", async () => {
  const queries: URLSearchParams[] = [];
  intercept();
  server.use(
    http.get("*/api/v1/tasks", ({ request }) => {
      const p = new URL(request.url).searchParams;
      queries.push(p);
      return HttpResponse.json({
        items: [],
        total_count: p.has("focus") ? 15 : 129,
        next_cursor: null,
        summary: { active: 68, waiting: 43, attention: 15, partial: 5, completed_today: 0 },
      });
    }),
  );
  window.history.replaceState(
    {},
    "",
    sessionTasksHref(session, { sequence: 0 }) + "&period=yesterday",
  );
  const user = userEvent.setup();
  render(<App />);
  const box = within(await screen.findByRole("region", { name: "任务状态统计" }));
  await user.click(box.getByRole("button", { name: /需要处理.*15/ }));
  await waitFor(() => expect(queries.at(-1)?.get("focus")).toBe("attention"));
  expect(await screen.findByText(/筛选结果 15 项/)).toBeVisible();
  expect(screen.getByRole("button", { name: /需要处理.*15/ })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await user.click(screen.getByRole("button", { name: /需要处理.*15/ }));
  await waitFor(() => expect(window.location.search).not.toContain("focus="));
  for (const q of queries) {
    expect(Object.fromEntries(q)).toMatchObject({
      include_summary: "true",
      live_session_id: session,
      sequence: "0",
    });
    expect(q.get("created_from")).toMatch(/T16:00:00/);
    expect(q.get("created_before")).toMatch(/T16:00:00/);
  }
});

it("旧服务忽略高级查询时隐藏不可信的行、计数和分页，允许用户显式移除条件", async () => {
  const requests = intercept();
  window.history.replaceState({}, "", "/tasks?focus=attention");
  render(<App />);
  expect(await screen.findByText("无法核验当前筛选")).toBeVisible();
  expect(screen.queryByText(/26 项/)).toBeNull();
  expect(screen.queryByRole("button", { name: "下一页" })).toBeNull();
  expect(screen.queryByRole("link", { name: /page-one/ })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: /清除「摘要 需要处理」筛选/ }));
  expect(await screen.findByRole("button", { name: "下一页" })).toBeEnabled();
  expect(requests.at(-1)?.has("focus")).toBe(false);
});

it.each(["live_segment.asr", "live_segment.correct"])(
  "旧标签按已保存分页核验同场重试阶段 %s，改变排序仍保持已核验关键词",
  async (kind) => {
    const { setTabValue } = useLayoutStore.getState();
    setTabValue(
      "/tasks",
      "tasks.live.search",
      JSON.stringify({ scope: session + "/0/retries", value: "旧词" }),
    );
    setTabValue(
      "/tasks",
      "tasks.live.page",
      JSON.stringify({
        scope: JSON.stringify([
          "",
          "live_segment.asr",
          "旧词",
          session,
          false,
          0,
          { q: "直播重试" },
          null,
        ]),
        page: 0,
      }),
    );
    const requests: URLSearchParams[] = [];
    intercept();
    server.use(
      http.get("*/api/v1/tasks", ({ request }) => {
        const params = new URL(request.url).searchParams;
        requests.push(params);
        return HttpResponse.json({
          items: [],
          total_count: 0,
          next_cursor: null,
          sort: params.get("sort") ?? "created",
          summary: { active: 0, waiting: 0, attention: 0, partial: 0, completed_today: 0 },
        });
      }),
    );
    window.history.replaceState(
      {},
      "",
      sessionTasksHref(session, { kind, sequence: 0, metric: "retries" }),
    );
    render(<App />);
    const user = userEvent.setup();
    const expected = kind === "live_segment.asr" ? "旧词" : "";
    expect(await screen.findByLabelText("搜索任务")).toHaveValue(expected);
    await user.click(screen.getByRole("button", { name: "平铺" }));
    await user.selectOptions(screen.getByLabelText("平铺排序"), "cost");
    await waitFor(() => expect(requests.at(-1)?.get("sort")).toBe("cost"));
    expect(screen.getByLabelText("搜索任务")).toHaveValue(expected);
    for (const params of requests) expect(params.get("q")).toBe(("直播重试 " + expected).trim());
  },
);
