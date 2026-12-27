import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { sessionTasksHref } from "./live/sessionTasks";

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
    { limit: "25", live_session_id: session, sequence: "0" },
  ]);
  expect(list.getByLabelText("搜索任务")).toHaveValue("");
  await user.click(list.getByRole("button", { name: "分组" }));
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
    expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({ limit: "25", q: "新的条件" }),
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
    { limit: "25", states: activeStates },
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
    states: activeStates,
    kind: "live.summary",
    q: "之前",
  });
  go(overviewTasks);
  expect(await list.findByText("当前筛选下没有任务")).toBeVisible();
  expect(list.getByRole("region", { name: "来自总览的进行中任务" })).toBeVisible();
  expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({ limit: "25", states: activeStates });
  await user.click(list.getByRole("button", { name: "恢复之前的筛选" }));
  expect(list.getByLabelText("搜索任务")).toHaveValue("之前");
  expect(list.getByLabelText("任务类型筛选")).toHaveValue("live.summary");
  expect(list.getByRole("group", { name: "状态筛选" })).toBeVisible();
});
