import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, expect, it } from "vitest";
import { TaskSummaryBar } from "./TaskSummaryBar";
import { App } from "../App";
import type { ApiSchemas } from "../api/client";
import { taskStateLabels } from "../components/taskStatus";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { BrowserEventSource } from "../test/setup";
import {
  taskKindsForFilter,
  taskLiveLink,
  liveResultTarget,
  taskPlatform,
  taskStateFilterGroup,
  taskStateFilters,
  taskStatesForFilter,
  compactTaskRange,
  taskUpdateLabeler,
} from "./taskPresentation";

// 与同片追溯测试一致，先加载路由模块，避免首次编译占用交互断言的等待时间。
beforeAll(async () => {
  await import("./TasksPage");
});

it("现行任务状态各属于一个筛选项，精确状态链接可反查", () => {
  const all = taskStateFilters.flatMap(({ id }) => taskStatesForFilter(id));
  expect(all.sort()).toEqual(
    Object.keys(taskStateLabels)
      .filter((state) => state !== "PARTIAL_SUCCESS")
      .sort(),
  );
  for (const state of all) {
    const group = taskStateFilterGroup(state);
    expect(taskStatesForFilter(group)).toContain(state);
  }
});

function originLive(sessionId: string): ApiSchemas["LiveSession"] {
  return {
    id: sessionId,
    creator_id: "00000000-0000-4000-8000-000000000501",
    creator_name: "海风说财经",
    platform_nickname: "海风财经号",
    title: "盘后复盘与下周市场展望",
    content_id: "00000000-0000-4000-8000-000000000502",
    platform: "douyin",
    platform_state: "LIVE",
    session_state: "ACTIVE",
    recording_state: "RECORDING",
    ai_state: "UNKNOWN",
    started_at: "2026-12-18T03:00:00Z",
    ended_at: null,
    recorded_ms: 360000,
    lag_ms: null,
    revision: 1,
    detected_at: "2026-12-18T02:59:00Z",
  };
}

it("按平台搜索全部任务，翻页保留搜索，整行可进入详情", async () => {
  const user = userEvent.setup();
  const bili = {
    ...taskFixture,
    kind: "bilibili.live",
    state: "RUNNING",
    control: "paused",
    progress: 0.35,
    attempt_no: 1,
  };
  const dy = {
    ...taskFixture,
    id: "00000000-0000-4000-8000-000000000102",
    kind: "douyin.live",
    state: "CANCELLED",
    control: "cancel_requested",
  };
  server.use(
    http.get("*/api/v1/tasks", ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (params.get("states") === "FAILED" || params.get("state") === "FAILED")
        return HttpResponse.json({ items: [], next_cursor: null });
      if (params.get("q") === "抖音")
        return HttpResponse.json({ items: [dy], total_count: 1, next_cursor: null });
      return HttpResponse.json(
        params.has("cursor")
          ? { items: [dy], next_cursor: null, total_count: 26 }
          : { items: [bili], next_cursor: "next", total_count: 26 },
      );
    }),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  expect(
    within(list.getByLabelText("任务类型筛选")).getByRole("option", {
      name: "提示词样本回放",
    }),
  ).toBeInTheDocument();
  const first = await list.findByRole("link", { name: /bilibili.live/ });
  expect(list.queryByRole("button", { name: /刷新/ })).not.toBeInTheDocument();
  expect(list.getAllByText("最近更新").length).toBeGreaterThan(0);
  expect(list.queryByText(/控制状态|北京/)).toBeNull();
  expect(first).toHaveTextContent("35%");
  expect(first).toHaveTextContent("1 次尝试");
  expect(first).toHaveAttribute("title", expect.stringContaining(bili.id));
  expect(first).not.toHaveTextContent(bili.id);
  expect(first.querySelector("time")).toHaveAttribute("title", "2026/12/14 08:00:00");
  expect(within(first).getByText("运行中 · 已暂停")).toBeVisible();
  expect(within(first).queryByText("已暂停")).toBeNull();
  expect(first.querySelector("svg rect[fill='#FB7299']")).toBeInTheDocument();
  expect(first.querySelector("svg rect[fill='#FB7299']")?.parentElement?.parentElement).toHaveClass(
    "size-9",
    "rounded-full",
    "overflow-hidden",
  );
  await user.type(list.getByLabelText("搜索任务"), `#${bili.id.slice(0, 8)}`);
  expect(first).toBeVisible();
  await user.click(list.getByLabelText("清空搜索"));
  await user.type(list.getByLabelText("搜索任务"), "抖音");
  await waitFor(() => expect(list.queryByRole("button", { name: "下一页" })).toBeNull());
  const second = await list.findByRole("link", { name: /douyin.live/ });
  expect(second).toHaveAttribute("href", "/tasks/" + dy.id);
  expect(second.querySelector("svg rect[fill='#161823']")).toBeInTheDocument();
  expect(second).toHaveTextContent("已取消");
  expect(second).not.toHaveTextContent("取消中");
  await user.click(list.getByLabelText("清空搜索"));
  expect(list.getAllByRole("link")).toHaveLength(1);
  await user.click(
    within(list.getByRole("group", { name: "状态筛选" })).getByRole("button", { name: "失败" }),
  );
  expect(await list.findByText("当前筛选下没有任务")).toBeVisible();
  expect(
    within(list.getByRole("group", { name: "状态筛选" })).getByRole("button", { name: "失败" }),
  ).toHaveAttribute("aria-pressed", "true");
  await user.click(list.getByRole("button", { name: "清除筛选" }));
  expect(
    within(list.getByRole("group", { name: "状态筛选" })).getByRole("button", { name: "全部" }),
  ).toHaveAttribute("aria-pressed", "true");
});

it("列表使用已有数据展示部分产出，区分自动重试、人工核对和暂停", async () => {
  const retry = {
    ...taskFixture,
    state: "RETRY_WAITING",
    attempt_no: 2,
    available_at: "2026-12-14T00:02:00Z",
  };
  const items = [
    {
      ...taskFixture,
      id: "partial",
      state: "PARTIAL_SUCCESS",
      reason: "音频不可用",
      missing_inputs: ["分片 #55"],
      progress: 0.6,
      context: { result_preview: "已完成前两段转写" },
    },
    { ...retry, id: "retry", reason: "转写超时" },
    { ...retry, id: "manual", reason: "unknown_external_side_effect" },
    { ...retry, id: "paused", control: "paused", reason: "user_paused" },
    { ...taskFixture, id: "auth", state: "WAITING_AUTH", reason: "awaiting_authorization" },
  ];
  let extraRequests = 0;
  server.use(
    http.get("*/api/v1/tasks", () => HttpResponse.json({ items, next_cursor: null })),
    http.get("*/api/v1/tasks/*", () => {
      extraRequests++;
      return HttpResponse.json({});
    }),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const [partial, automatic, manual, paused, auth] = await list.findAllByRole("link");
  expect(partial).toHaveTextContent("音频不可用 · 缺失输入：分片 #55");
  expect(partial).toHaveTextContent("已完成前两段转写");
  expect(partial).toHaveTextContent("60%");
  expect(automatic).toHaveTextContent("最早重试 2026/12/14 08:02");
  expect(automatic).toHaveTextContent("2 次尝试");
  expect(automatic).toHaveTextContent("转写超时");
  expect(manual).toHaveTextContent("需先人工核对");
  expect(paused).toHaveTextContent("恢复后将继续执行");
  expect(auth).toHaveTextContent("完成对应的平台授权验证");
  expect(list.getAllByText(/最早重试/)).toHaveLength(1);
  expect(list.queryByText(/unknown_external_side_effect|user_paused|暂无已登记结果/)).toBeNull();
  expect(extraRequests).toBe(0);
});

it("翻页等待时禁用重复请求，失败后保留已有任务并原地重试", async () => {
  const user = userEvent.setup();
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let requests = 0;
  server.use(
    http.get("*/api/v1/tasks", async ({ request }) => {
      if (!new URL(request.url).searchParams.has("cursor"))
        return HttpResponse.json({ items: [taskFixture], next_cursor: "more", total_count: 26 });
      requests++;
      await gate;
      if (requests === 1)
        return HttpResponse.json(
          {
            type: "about:blank",
            title: "暂不可用",
            status: 400,
            code: "BAD_REQUEST",
            retryable: false,
            request_id: "page",
          },
          { status: 400 },
        );
      return HttpResponse.json({
        items: [{ ...taskFixture, id: "added", kind: "douyin.live" }],
        total_count: 26,
        next_cursor: null,
      });
    }),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const more = await list.findByRole("button", { name: "下一页" });
  expect(list.getByRole("navigation", { name: "分页" })).toHaveTextContent(
    "共 26 条 · 第 1 / 2 页",
  );
  const first = list.getByRole("link", { name: /运行时模拟任务/ });
  expect(first.querySelector(".lucide-list-checks")?.parentElement).toHaveClass(
    "size-9",
    "rounded-full",
  );
  try {
    await user.click(more);
    await waitFor(() => expect(more).toHaveAttribute("aria-busy", "true"));
    expect(more).toBeDisabled();
    more.click();
    expect(first).toBeVisible();
    expect(list.queryByRole("status", { name: "正在加载任务" })).toBeNull();
  } finally {
    release();
  }
  const retry = await list.findByRole("button", { name: "重试加载" });
  expect(requests).toBe(1);
  expect(first).toBeVisible();
  await user.click(retry);
  expect(await list.findByRole("link", { name: /douyin.live/ })).toBeVisible();
  expect(first).not.toBeInTheDocument();
  await user.click(list.getByRole("button", { name: "上一页" }));
  expect(list.getByRole("link", { name: /运行时模拟任务/ })).toBeVisible();
  expect(requests).toBe(2);
});

it.each(["runtime.fake", "notdouyin.live", "bilibili.douyin.sync"])("不为 %s 推断平台", (kind) => {
  expect(taskPlatform(kind)).toBeNull();
});

const endpoint = "*/api/v1/tasks/" + taskFixture.id;
function renderDetail() {
  window.history.replaceState({}, "", "/tasks/" + taskFixture.id);
  render(<App />);
}

it("任务复核被拒绝后隐藏标题、详情和已打开的追踪抽屉", async () => {
  let denied = false;
  let reads = 0;
  server.use(
    http.get(endpoint, () => {
      reads++;
      return denied
        ? HttpResponse.json({}, { status: 403 })
        : HttpResponse.json({ ...taskFixture, context: { content_title: "受限任务标题" } });
    }),
    http.get(endpoint + "/attempts", () =>
      HttpResponse.json({ items: [], next_cursor: null, total_count: 0 }),
    ),
    http.get(endpoint + "/trace", () =>
      HttpResponse.json({ items: [], next_cursor: null, total_count: 0 }),
    ),
  );
  renderDetail();
  await userEvent.click(await screen.findByRole("button", { name: "更多详情" }, { timeout: 5000 }));
  await screen.findByRole("dialog", { name: "更多详情" });
  expect(screen.getAllByText("受限任务标题").length).toBeGreaterThan(0);
  expect(reads).toBe(1);
  denied = true;
  const source = BrowserEventSource.instances.at(-1);
  if (!source) throw new Error("没有事件连接");
  act(() => {
    source.dispatchEvent(
      new MessageEvent("stream.reset", { data: JSON.stringify({ reason: "cursor_expired" }) }),
    );
  });
  await screen.findByText("任务详情加载失败", {}, { timeout: 5000 });
  expect(screen.queryByText("受限任务标题")).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("button", { name: "更多详情" })).toBeNull();
});

it("任务详情把控制状态并入同一个状态标签", async () => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        state: "RUNNING",
        control: "paused",
        progress: 0.42,
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const heading = await screen.findByRole("heading", { name: "运行时模拟任务", level: 1 });
  const header = heading.closest("header");
  if (!header) throw new Error("任务名称应位于详情页头");
  expect(within(header).getByText("运行中 · 已暂停")).toBeVisible();
  expect(within(header).queryByText("已暂停")).toBeNull();
});

it("模拟任务表单可配置运行参数并提交运行时任务", async () => {
  const user = userEvent.setup();
  let payload: { work_ms: number; steps: number; mode: string } | null = null;
  let csrfToken: string | null = null;
  server.use(
    http.post("*/api/v1/fake/tasks", async ({ request }) => {
      payload = (await request.json()) as { work_ms: number; steps: number; mode: string };
      csrfToken = request.headers.get("x-csrf-token");
      return HttpResponse.json(
        {
          task_id: taskFixture.id,
          state: "PENDING",
          status_url: `/api/v1/tasks/${taskFixture.id}`,
        },
        { status: 202 },
      );
    }),
    http.get(endpoint, () => HttpResponse.json(taskFixture)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await user.click(await list.findByRole("button", { name: "新建模拟任务" }));
  const dialog = within(await screen.findByRole("dialog", { name: "新建模拟任务" }));
  expect(dialog.getByRole("radio", { name: /运行时模拟任务/ })).toBeChecked();
  await user.selectOptions(dialog.getByLabelText("运行结果"), "terminal_failure");
  const workMs = dialog.getByLabelText("预计耗时（毫秒）");
  await user.clear(workMs);
  await user.type(workMs, "3200");
  const steps = dialog.getByLabelText("进度步数");
  await user.clear(steps);
  await user.type(steps, "8");
  await user.click(dialog.getByRole("button", { name: "开始运行" }));
  await waitFor(() =>
    expect(payload).toEqual({ work_ms: 3200, steps: 8, mode: "terminal_failure" }),
  );
  expect(csrfToken).toBe("test-csrf-token");
  await waitFor(() => expect(window.location.pathname).toBe("/tasks/" + taskFixture.id));
});

it("模拟任务表单切换到 AI 场景后提交问题与费用场景", async () => {
  const user = userEvent.setup();
  let payload: { question: string; scenario: string } | null = null;
  server.use(
    http.post("*/api/v1/fake/ai-tasks", async ({ request }) => {
      payload = (await request.json()) as { question: string; scenario: string };
      return HttpResponse.json(
        {
          task_id: taskFixture.id,
          state: "PENDING",
          status_url: `/api/v1/tasks/${taskFixture.id}`,
        },
        { status: 202 },
      );
    }),
    http.get(endpoint, () => HttpResponse.json({ ...taskFixture, kind: "ai.fake" })),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await user.click(await list.findByRole("button", { name: "新建模拟任务" }));
  const dialog = within(await screen.findByRole("dialog", { name: "新建模拟任务" }));
  await user.click(dialog.getByRole("radio", { name: /AI 模拟任务/ }));
  expect(dialog.getByLabelText("费用场景")).toHaveValue("success");
  await user.selectOptions(dialog.getByLabelText("费用场景"), "unknown_cost");
  const question = dialog.getByLabelText("问题内容");
  await user.clear(question);
  await user.type(question, "   测试未知费用如何进入对账。   ");
  await user.click(dialog.getByRole("button", { name: "开始运行" }));
  await waitFor(() =>
    expect(payload).toEqual({ question: "测试未知费用如何进入对账。", scenario: "unknown_cost" }),
  );
  await waitFor(() => expect(window.location.pathname).toBe("/tasks/" + taskFixture.id));
});

it("执行记录加载失败可重试，分页展开后能查看执行 ID", async () => {
  const user = userEvent.setup();
  let failed = true;
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({ ...taskFixture, kind: "ai.fake", state: "RUNNING", progress: 0.42 }),
    ),
    http.get(endpoint + "/attempts", ({ request }) => {
      if (failed)
        return HttpResponse.json(
          {
            title: "不可用",
            status: 404,
            code: "NOT_FOUND",
            type: "about:blank",
            request_id: "attempts",
            retryable: false,
          },
          { status: 404 },
        );
      const next = new URL(request.url).searchParams.has("cursor");
      return HttpResponse.json({
        items: [
          {
            id: next ? "older-id" : "latest-id",
            attempt_no: next ? 1 : 2,
            state: next ? "FAILED" : "RUNNING",
            started_at: null,
            ended_at: null,
            error_code: next ? "TIMEOUT" : null,
          },
        ],
        next_cursor: next ? null : "2",
      });
    }),
  );
  renderDetail();
  expect(await screen.findByRole("progressbar")).toHaveAttribute("aria-valuenow", "42");
  const heading = screen.getByRole("heading", { name: "AI 模拟任务", level: 1 });
  const header = heading.closest("header");
  if (!header) throw new Error("任务名称应位于详情页头");
  expect(within(header).queryByText("ai.fake")).toBeNull();
  expect(within(header).getByText("#00000000")).toHaveAttribute("title", taskFixture.id);
  await user.click(within(header).getByRole("button", { name: "复制任务 ID" }));
  expect(await navigator.clipboard.readText()).toBe(taskFixture.id);
  expect(header.querySelector(".lucide-bot")?.parentElement).toHaveClass("size-13", "rounded-full");
  const summary = within(screen.getByRole("region", { name: "执行概况" }));
  expect(summary.queryByText("ai.fake")).toBeNull();
  expect(summary.queryByText("AI 模拟任务")).toBeNull();
  const status = screen.getByRole("region", { name: "任务状态" });
  expect(within(status).getByText("42%")).toBeVisible();
  expect(
    status.compareDocumentPosition(screen.getByRole("region", { name: "执行概况" })) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(summary.getByText("最近更新", { exact: true })).toBeVisible();
  expect(summary.getByText("2026/12/14 08:00:00")).toBeVisible();
  expect(summary.queryByText("可调度时间")).toBeNull();
  expect(summary.getByText("尚未开始")).toBeVisible();
  expect(screen.queryByRole("region", { name: "任务内容" })).toBeNull();
  expect(screen.queryByRole("region", { name: "实际处理结果" })).toBeNull();
  expect(screen.queryByText("第 0 版", { exact: true })).toBeNull();
  expect(screen.getByRole("tab", { name: "任务详情 · AI 模拟任务 · #00000000" })).toHaveTextContent(
    "任务详情 · AI 模拟任务",
  );
  expect(screen.queryByText("执行记录加载失败")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "更多详情" }));
  expect(await screen.findByText("执行记录加载失败")).toBeVisible();
  const drawer = within(screen.getByRole("dialog", { name: "更多详情" }));
  expect(drawer.getByRole("heading", { name: "执行过程", level: 3 })).toBeVisible();
  expect(drawer.queryByRole("region", { name: "技术详情" })).not.toBeInTheDocument();
  expect(drawer.queryByText("ai.fake")).not.toBeInTheDocument();
  expect(drawer.queryByText("第 0 版", { exact: true })).not.toBeInTheDocument();
  expect(screen.queryByText(/北京/)).toBeNull();
  expect(screen.queryByRole("button", { name: /刷新/ })).not.toBeInTheDocument();
  expect(drawer.queryByText("暂无执行记录")).not.toBeInTheDocument();
  failed = false;
  await user.click(drawer.getByRole("button", { name: "重试执行记录" }));
  await user.click(await drawer.findByRole("button", { name: "下一页" }));
  expect(await screen.findByText(/错误码.*TIMEOUT/)).toBeVisible();
  expect(screen.getByText("older-id")).toBeVisible();
  expect(screen.queryByText("latest-id")).not.toBeInTheDocument();
});

it.each([
  ["SUCCESS", "none"],
  ["FAILED", "none"],
  ["RUNNING", "none"],
  ["RUNNING", "paused"],
])("任务详情只读（%s，%s）", async (state, control) => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        state,
        control,
        cancel_allowed: state === "RUNNING",
        delete_blocker: null,
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const detail = within(await screen.findByTestId("task-detail-page"));
  expect(detail.getByRole("button", { name: /复制任务 ID/ })).toBeVisible();
  expect(detail.queryByRole("button", { name: /重跑|删除|更多操作|暂停|恢复|取消/ })).toBeNull();
  expect(detail.queryByText("允许取消")).toBeNull();
});

it("展示真实任务的处理对象、范围、产出并可按博主和任务名称搜索", async () => {
  const user = userEvent.setup();
  const versionId = "00000000-0000-4000-8000-000000000444";
  const task = {
    ...taskFixture,
    kind: "live_segment.correct",
    content_id: "00000000-0000-4000-8000-000000000333",
    state: "SUCCESS",
    progress: 1,
    result_version_ids: [versionId],
    context: {
      content_title: "年度策略复盘",
      creator_name: "海风财经",
      platform: "bilibili",
      live_session_id: "00000000-0000-4000-8000-000000000222",
      playback_start_ms: 1440000,
      scope: "第 1 段 · 分片 #12 · 00:24:00–00:26:00",
      result_summary: "采纳 1 处校对修改",
      result_preview: "今日关注上证指数。",
      result_detail: {
        version_id: versionId,
        text: "今日关注上证指数。",
        source_text: "今日关注上正指数。",
        edits: [{ original: "上正指数", replacement: "上证指数", reason: "财经术语校对" }],
      },
      simulated: false,
    },
  };
  server.use(
    http.get("*/api/v1/tasks", () => HttpResponse.json({ items: [task], next_cursor: null })),
    http.get(endpoint, () => HttpResponse.json(task)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const row = await list.findByRole("link", { name: /校对/ });
  expect(row).toHaveTextContent("年度策略复盘");
  expect(row).toHaveTextContent("海风财经");
  expect(within(row).getByText(`#${task.id.slice(0, 8)}`)).toHaveAttribute("title", task.id);
  expect(row).not.toHaveTextContent("B站");
  expect(row).toHaveTextContent("24:00 – 26:00");
  expect(row).toHaveTextContent("已采纳 1 处修改");
  expect(row).toHaveTextContent("今日关注上证指数。");
  expect(row).not.toHaveTextContent("100%");
  await user.type(list.getByLabelText("搜索任务"), "海风财经 校对");
  expect(row).toBeVisible();
  await user.click(row);
  const header = screen.getByTestId("task-detail-page").querySelector("header");
  if (!header) throw new Error("任务详情应有页头");
  const heading = within(header).getByRole("heading", { name: "年度策略复盘", level: 1 });
  expect(heading).toBeVisible();
  expect(within(heading).queryByRole("link")).toBeNull();
  expect(header).toHaveTextContent("海风财经");
  expect(header).toHaveTextContent("逐字稿校对");
  expect(screen.queryByRole("region", { name: "任务状态" })).toBeNull();
  expect(header).toHaveTextContent(task.context.scope);
  const outputs = within(screen.getByRole("region", { name: "实际处理结果" }));
  const locate = within(header).getByRole("link", { name: "定位分片" });
  expect(locate).toHaveAttribute("href", `/live/${task.context.live_session_id}`);
  expect(header.querySelectorAll(`a[href="/live/${task.context.live_session_id}"]`)).toHaveLength(
    1,
  );
  expect(outputs.getByText("已采纳 1 处修改")).toBeVisible();
  expect(outputs.getByLabelText("校对后逐字稿")).toHaveTextContent(task.context.result_detail.text);
  await user.click(outputs.getByRole("button", { name: "复制校对后逐字稿" }));
  expect(await navigator.clipboard.readText()).toBe(task.context.result_detail.text);
  expect(outputs.queryByText("修改明细")).toBeNull();
  await user.click(outputs.getByRole("button", { name: "已采纳 1 处修改" }));
  expect(outputs.getByText("上正指数", { exact: true })).toBeVisible();
  expect(outputs.getByText("上证指数", { exact: true })).toBeVisible();
  await user.click(outputs.getByRole("button", { name: "原文" }));
  expect(outputs.getByText("今日关注上正指数。")).toBeVisible();
  await user.click(outputs.getByRole("button", { name: "复制原文" }));
  expect(await navigator.clipboard.readText()).toBe(task.context.result_detail.source_text);
  await user.click(outputs.getByRole("button", { name: "差异对比" }));
  expect(outputs.getByText("差异 1 / 1")).toBeVisible();
  await user.click(outputs.getByRole("button", { name: "定位差异" }));
  const diff = outputs.getByLabelText("差异对比");
  expect(diff.querySelector("del")).toHaveTextContent("正");
  expect(diff.querySelector("ins")).toHaveTextContent("证");
  await user.click(outputs.getByRole("button", { name: "复制前后文本" }));
  expect(await navigator.clipboard.readText()).toBe(
    "原文\n今日关注上正指数。\n\n校对后\n今日关注上证指数。",
  );
  expect(screen.queryByRole("progressbar")).toBeNull();
  expect(screen.queryByText("任务版本")).toBeNull();
  await user.click(screen.getByText("更多详情"));
  const drawer = within(await screen.findByRole("dialog", { name: "更多详情" }));
  expect(drawer.queryByText("结果版本（1 个）")).not.toBeInTheDocument();
  expect(drawer.queryByTitle(versionId)).not.toBeInTheDocument();
  expect(drawer.queryByText("任务版本")).not.toBeInTheDocument();
});

it("默认按内容区分场次和平台，按类型保留原分组，平铺保留原顺序，类型和状态可组合搜索", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  const task = {
    ...taskFixture,
    kind: "live_segment.correct",
    content_id: "content-1",
    state: "SUCCESS",
    progress: 1,
    context: {
      content_title: "收盘复盘",
      creator_name: "海风",
      live_session_id: "session-1",
      platform: "douyin",
      scope: "第 1 段 · 分片 #57 · 00:28:31.779–00:29:01.789",
      result_summary: "采纳 0 处校对修改",
    },
  };
  const items = [
    { ...task, id: "first" },
    { ...task, id: "other", kind: "live_segment.asr" },
    { ...task, id: "second", state: "FAILED" },
    { ...task, id: "another", context: { ...task.context, live_session_id: "session-2" } },
    { ...task, id: "different", context: { ...task.context, platform: "bilibili" } },
  ];
  server.use(
    http.get("*/api/v1/tasks", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      return HttpResponse.json({
        items: items.filter(
          (t) =>
            (!params.has("state") || t.state === params.get("state")) &&
            (!params.has("states") || (params.get("states") ?? "").split(",").includes(t.state)) &&
            (!params.has("kind") || t.kind === params.get("kind")) &&
            (!params.has("kinds") || (params.get("kinds") ?? "").split(",").includes(t.kind)),
        ),
        next_cursor: "more",
      });
    }),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const byContent = await list.findByRole("button", { name: /收盘复盘.*2 类任务.*本页 3 条/ });
  expect(list.getByRole("button", { name: "按内容" })).toHaveAttribute("aria-pressed", "true");
  const mixed = list.getByRole("link", { name: /收盘复盘.*海风.*直播转写/ });
  expect(mixed).toHaveAttribute("href", "/tasks/other");
  expect(list.getAllByRole("link")[1]).toBe(mixed);
  expect(within(mixed).getByText("直播转写")).toBeVisible();
  expect(within(mixed).getByText("#other")).toBeVisible();
  expect(within(mixed).queryByTitle("收盘复盘")).toBeNull();
  await user.click(byContent);
  expect(list.getAllByRole("link")).toHaveLength(2);
  await user.click(list.getByRole("button", { name: "按类型" }));
  const group = await list.findByRole("button", { name: /校对.*本页 2 条/ });
  expect(group).toHaveTextContent("已完成 1");
  expect(group).toHaveTextContent("失败 1");
  expect(list.getAllByRole("link")[0]).toHaveAccessibleName(/海风/);
  expect(list.getAllByRole("link")[0]).toHaveTextContent("未采纳修改");
  expect(list.getAllByRole("link")[0]).toHaveTextContent("#first");
  expect(list.getAllByRole("link")[1]).toHaveAttribute("href", "/tasks/second");
  expect(list.getAllByRole("link")[1]).toHaveTextContent("#second");
  await user.click(list.getByRole("button", { name: "收起本页" }));
  expect(list.getAllByRole("link")).toHaveLength(3);
  await user.click(list.getByRole("button", { name: "展开本页" }));
  expect(list.getAllByRole("link")).toHaveLength(5);
  await user.click(group);
  expect(list.getAllByRole("link")).toHaveLength(3);
  await user.click(list.getByRole("button", { name: "平铺" }));
  expect(list.getAllByRole("link").map((el) => el.getAttribute("href"))).toEqual(
    items.map((t) => "/tasks/" + t.id),
  );
  await user.click(list.getByRole("button", { name: "按类型" }));
  expect(list.getByRole("button", { name: /本页 2 条/ })).toHaveAttribute("aria-expanded", "false");
  await user.selectOptions(list.getByLabelText("任务类型筛选"), "live_segment.correct");
  await user.click(
    within(list.getByRole("group", { name: "状态筛选" })).getByRole("button", { name: "失败" }),
  );
  await user.type(list.getByLabelText("搜索任务"), "海风");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("海风"));
  expect(requests.at(-1)?.get("kind")).toBe("live_segment.correct");
  expect(requests.at(-1)?.get("states")).toBe("FAILED");
  expect(await list.findByRole("link")).toHaveAttribute("href", "/tasks/second");
  await user.click(list.getByRole("button", { name: "清除筛选" }));
  expect(list.getByLabelText("任务类型筛选")).toHaveValue("");
  expect(
    within(list.getByRole("group", { name: "状态筛选" })).getByRole("button", { name: "全部" }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(list.getByLabelText("搜索任务")).toHaveValue("");
});

it("时间范围保留跨小时端点，同秒精度和非时间范围保持原样", () => {
  expect(compactTaskRange("00:28:31.779–00:29:01.789")).toBe("28:31 – 29:01");
  expect(compactTaskRange("00:59:56.100–01:00:00")).toBe("00:59:56 – 01:00:00");
  expect(compactTaskRange("00:00:01.123–00:00:01.456")).toBe("00:00:01.123–00:00:01.456");
  expect(compactTaskRange("正常完成")).toBe("正常完成");
});

it("按北京日期缩短更新时间，跨年仍能识别昨天", () => {
  const label = taskUpdateLabeler(new Date("2026-12-31T16:01:02Z"));
  expect(label("2027/01/01 00:01:02")).toBe("00:01");
  expect(label("2026/12/31 23:58:12")).toBe("昨天 23:58");
  expect(label("2026/12/30 12:00:00")).toBe("2026/12/30");
  expect(taskUpdateLabeler(new Date("2026-12-21T01:00:00Z"))("2026/12/01 08:01:02")).toBe(
    "12/01 08:01",
  );
});

it.each([
  ["保持原文", "未发生修改"],
  [null, "未采纳修改"],
])("原文为 %s 时仅展示可核实结论", async (source, label) => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        kind: "live_segment.correct",
        state: "SUCCESS",
        attempt_no: 1,
        context: {
          result_summary: "采纳 0 处校对修改",
          result_detail: { text: "保持原文", source_text: source, version_id: "v", edits: [] },
        },
      }),
    ),
    http.get(endpoint + "/attempts", () =>
      HttpResponse.json({
        items: [
          {
            id: "attempt",
            attempt_no: 1,
            state: "SUCCEEDED",
            started_at: "2026-12-13T23:59:50Z",
            ended_at: taskFixture.updated_at,
            duration_ms: 10000,
            error_code: null,
          },
        ],
        next_cursor: null,
      }),
    ),
  );
  renderDetail();
  expect(await screen.findByText(label)).toBeVisible();
  expect(screen.queryByRole("button", { name: "差异对比" })).toBeNull();
  expect(screen.queryByRole("link", { name: "定位分片" })).toBeNull();
  expect(await screen.findByText("10 秒", { exact: true })).toBeVisible();
  expect(screen.queryByText("最近更新")).toBeNull();
  expect(screen.queryByText("执行步骤")).not.toBeInTheDocument();
  const more = screen.getByRole("button", { name: "更多详情" });
  expect(more).toHaveAttribute("aria-haspopup", "dialog");
  expect(more).toHaveAccessibleDescription("查看执行过程、调用信息和关联任务");
  expect(more.closest("header")).toHaveClass("detail-header");
  expect(screen.queryByRole("dialog", { name: "更多详情" })).not.toBeInTheDocument();
  await userEvent.click(more);
  const drawer = within(await screen.findByRole("dialog", { name: "更多详情" }));
  expect(drawer.getByText("逐字稿校对 · 第 1 次尝试")).toBeVisible();
  expect(
    drawer.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent),
  ).toEqual(["执行过程", "调用信息", "关联任务"]);
  for (const title of ["执行步骤", "调用明细", "模型与版本"])
    expect(drawer.getByRole("heading", { name: title, level: 4 })).toHaveClass("sr-only");
  expect(drawer.queryByText("技术详情")).not.toBeInTheDocument();
  expect(drawer.queryByRole("tablist")).not.toBeInTheDocument();
  const history = within(drawer.getByRole("region", { name: "执行记录" }));
  const attempt = history.getByRole("button", { name: /查看执行记录/ });
  expect(attempt).toHaveAttribute("aria-expanded", "false");
  expect(history.queryByText("执行 ID")).toBeNull();
  await userEvent.click(attempt);
  expect(attempt).toHaveAttribute("aria-expanded", "true");
  expect(history.getByText("执行 ID")).toBeVisible();
  expect(history.getByText("attempt")).toBeVisible();
  await userEvent.click(attempt);
  expect(history.queryByText("执行 ID")).toBeNull();
  expect(attempt).toHaveFocus();
  expect(drawer.queryByRole("button", { name: "收起" })).not.toBeInTheDocument();
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("dialog", { name: "更多详情" })).not.toBeInTheDocument();
  expect(more).toHaveFocus();
});

it("更多详情收窄并去掉执行记录重复标题，保留紧凑的执行标识与状态码", async () => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        state: "FAILED",
        attempt_no: 1,
        reason: "连接中断",
      }),
    ),
    http.get(endpoint + "/attempts", () =>
      HttpResponse.json({
        items: [
          {
            id: "2b001d2b-f21a-4a67-9a6e-45a1f72d82c1",
            attempt_no: 1,
            state: "LOST",
            started_at: "2026-12-23T06:00:45Z",
            ended_at: "2026-12-23T06:01:50Z",
            duration_ms: 64708,
            error_code: "LEASE_EXPIRED",
          },
        ],
        next_cursor: null,
      }),
    ),
  );
  renderDetail();
  await userEvent.setup().click(await screen.findByRole("button", { name: "更多详情" }));
  const dialog = await screen.findByRole("dialog", { name: "更多详情" });
  expect(dialog).toHaveClass("w-[440px]", "max-w-[calc(100vw-16px)]");
  const drawer = within(dialog);
  const user = userEvent.setup();
  const navigation = within(drawer.getByRole("navigation", { name: "详情内定位" }));
  expect(navigation.getByRole("button", { current: "location" })).toHaveAccessibleName(
    "定位到执行过程",
  );
  expect(drawer.queryByRole("button", { name: /加宽详情|恢复默认宽度/ })).toBeNull();
  for (const title of ["关联任务", "调用信息", "执行过程"]) {
    const jump = navigation.getByRole("button", { name: "定位到" + title });
    await user.click(jump);
    expect(navigation.getByRole("button", { current: "location" })).toBe(jump);
    expect(drawer.getByRole("region", { name: title })).toHaveFocus();
  }
  expect(dialog).not.toHaveClass("sm:w-[min(840px,calc(100vw-16px))]");
  expect(drawer.getByRole("heading", { name: "执行过程", level: 3 })).toBeVisible();
  const history = within(drawer.getByRole("region", { name: "执行记录" }));
  expect(await history.findByText("第 1 次尝试")).toBeVisible();
  expect(history.getByText("失去连接")).toBeVisible();
  expect(history.getByText("错误码 LEASE_EXPIRED")).toBeVisible();
  expect(history.getByText("执行 ID")).toBeVisible();
  expect(history.getByText("状态码")).toBeVisible();
  expect(history.getByText("LOST")).toBeVisible();
  expect(history.queryByRole("heading", { name: "执行记录" })).not.toBeInTheDocument();
});

it("失败原因与最新错误码突出展示，不将旧尝试时间当成任务耗时", async () => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        state: "FAILED",
        attempt_no: 2,
        reason: "输入不可用",
        missing_inputs: ["音频分片"],
      }),
    ),
    http.get(endpoint + "/attempts", () =>
      HttpResponse.json({
        items: [
          {
            id: "latest",
            attempt_no: 2,
            state: "FAILED",
            started_at: null,
            ended_at: null,
            error_code: "MEDIA_MISSING",
          },
          {
            id: "older",
            attempt_no: 1,
            state: "FAILED",
            started_at: null,
            ended_at: null,
            error_code: "TIMEOUT",
            duration_ms: 5000,
          },
        ],
        next_cursor: null,
      }),
    ),
  );
  renderDetail();
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("MEDIA_MISSING"));
  expect(screen.getByRole("alert")).toHaveTextContent("音频分片");
  expect(screen.getByRole("alert")).toHaveTextContent("输入不可用");
  expect(screen.getByRole("region", { name: "执行概况" })).not.toHaveTextContent("5 秒");
});

it("重试等待优先显示失败原因、计划时间，不显示空结果", async () => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        state: "RETRY_WAITING",
        attempt_no: 1,
        reason: "转写超时",
        available_at: "2026-12-14T00:02:00Z",
      }),
    ),
    http.get(endpoint + "/attempts", () =>
      HttpResponse.json({
        items: [
          {
            id: "a",
            state: "FAILED",
            attempt_no: 1,
            error_code: "TIMEOUT",
            started_at: null,
            ended_at: null,
          },
        ],
        next_cursor: null,
      }),
    ),
  );
  renderDetail();
  const status = await screen.findByRole("region", { name: "任务状态" });
  expect(status).toHaveTextContent("转写超时");
  expect(status).toHaveTextContent("请等待系统自动重试");
  expect(status).toHaveTextContent("最早重试时间：2026/12/14 08:02");
  await waitFor(() => expect(status).toHaveTextContent("TIMEOUT"));
  expect(screen.queryByRole("region", { name: "实际处理结果" })).toBeNull();
  expect(screen.queryByText("暂无进度")).toBeNull();
});

it("真实缺失时保留已有结果并在摘要前说明缺失输入", async () => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        state: "PARTIAL_SUCCESS",
        kind: "live_segment.classify_entities",
        progress: 0.6,
        missing_inputs: ["分片 3"],
        context: { result_summary: "2 个实体提及" },
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("分片 3");
  expect(screen.getByText("未交付")).toBeVisible();
  expect(within(alert).getByRole("progressbar")).toHaveAttribute("aria-valuenow", "60");
  const summary = screen.getByText("2 个实体提及");
  expect(summary).toBeVisible();
  expect(alert.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(
    summary.compareDocumentPosition(screen.getByRole("region", { name: "执行概况" })) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  const outputs = within(screen.getByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByRole("heading", { name: "财经实体识别" })).toBeVisible();
});

it("阶段报告显示非最终总结说明、覆盖情况和冻结正文，不提供正式结果页跳转", async () => {
  const partial =
    "直播摘录（部分报告）\n\n当前材料只覆盖直播开头的片段。\n\n开头 · 原稿\n只复述这一片段中有直接依据的内容。";
  const task = {
    ...taskFixture,
    kind: "live.partial_report",
    content_id: "00000000-0000-4000-8000-000000000333",
    state: "PARTIAL_SUCCESS",
    progress: 1,
    attempt_no: 1,
    context: {
      content_title: "年度策略复盘",
      creator_name: "海风财经",
      platform: "douyin",
      result_summary: "直播摘录（部分报告）",
      result_detail: {
        version_id: "00000000-0000-4000-8000-000000000444",
        text: partial,
        source_text: null,
        edits: null,
        title: "直播摘录（部分报告）",
        brief: "转录覆盖 33.33%；存在 1 条缺失记录",
      },
      simulated: true,
    },
  };
  server.use(
    http.get(endpoint, () => HttpResponse.json(task)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const outputs = within(await screen.findByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByRole("heading", { name: "阶段报告" })).toBeVisible();
  expect(outputs.getByText("阶段报告、非最终总结")).toBeVisible();
  expect(outputs.getByText("转录覆盖 33.33%；存在 1 条缺失记录")).toBeVisible();
  expect(outputs.getByRole("heading", { name: "阶段报告正文" })).toBeVisible();
  expect(outputs.getByLabelText("阶段报告正文")).toHaveTextContent("直播摘录（部分报告）");
  expect(outputs.getByText("辅助任务 · 仅供追溯")).toBeVisible();
  expect(outputs.getByText("模拟结果")).toBeVisible();
  expect(outputs.queryByRole("link", { name: /直播总结/ })).toBeNull();
});

it("财经实体识别只列出名称、类型和提及关系", async () => {
  const task = {
    ...taskFixture,
    kind: "live_segment.classify_entities",
    state: "SUCCESS",
    context: {
      creator_name: "海风财经",
      scope: "第 1 段 · 分片 #2 · 00:00:10–00:00:20",
      simulated: false,
      result_summary: "1 个实体提及",
      result_detail: {
        version_id: null,
        text: "上证指数 · index · 提及",
        source_text: null,
        edits: null,
        title: "财经实体识别",
        brief: "1 个实体提及",
        sections: [{ heading: "上证指数", text: "index" }],
      },
    },
  };
  server.use(
    http.get(endpoint, () => HttpResponse.json(task)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const outputs = within(await screen.findByRole("region", { name: "实际处理结果" }));
  const list = within(outputs.getByRole("list", { name: "实体提及结果" }));
  expect(list.getByText("上证指数")).toBeVisible();
  expect(list.getByText("指数")).toBeVisible();
  expect(list.getByText("提及")).toBeVisible();
  expect(outputs.queryByText(/置信度|正文位置|消歧/)).toBeNull();
});

it("报告索引显示分块与原文关联数量及对应阶段报告版本", async () => {
  const task = {
    ...taskFixture,
    kind: "live.partial_report.index",
    state: "SUCCESS",
    context: {
      creator_name: "海风财经",
      scope: "第 1 版阶段报告",
      simulated: true,
      result_summary: "已建立 2 个分块，其中 1 个关联原文",
      result_detail: {
        version_id: "00000000-0000-4000-8000-000000000444",
        text: "已建立 2 个分块，其中 1 个关联原文。索引来源：第 1 版阶段报告。",
        source_text: null,
        edits: null,
        title: "报告索引",
        brief: "已建立 2 个分块，其中 1 个关联原文",
        sections: [{ heading: "索引来源", text: "第 1 版阶段报告" }],
      },
    },
  };
  server.use(
    http.get(endpoint, () => HttpResponse.json(task)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const outputs = within(await screen.findByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByRole("heading", { name: "报告索引" })).toBeVisible();
  expect(outputs.getByText("已建立 2 个分块，其中 1 个关联原文")).toBeVisible();
  expect(outputs.getByText("第 1 版阶段报告")).toBeVisible();
  expect(outputs.queryByText(/分词|检索结果/)).toBeNull();
});

it("外部调用结果未知时要求先核对，不承诺自动重试时间", async () => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        state: "RETRY_WAITING",
        attempt_no: 1,
        reason: "unknown_external_side_effect",
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const status = await screen.findByRole("region", { name: "任务状态" });
  expect(status).toHaveTextContent("需先人工核对");
  expect(status).not.toHaveTextContent(/重试时间|系统重试|unknown_external_side_effect/);
});

it("任务列表和执行概况区分小额账单和零费用，分币种提示未结费用", async () => {
  const task = {
    ...taskFixture,
    state: "SUCCESS",
    context: {
      bills: [
        {
          currency: "CNY",
          amount: "0.00000001",
          estimated: true,
          cost_sources: [{ source: "manual_upper_bound", amount: "0.00000001" }],
          pending: false,
          unknown: true,
          tokens: 1001,
        },
        {
          currency: "USD",
          amount: "1.20000000",
          estimated: false,
          pending: false,
          unknown: false,
          cost_sources: [
            { source: "reported", amount: "1.00" },
            { source: "reconciled", amount: "0.20" },
          ],
        },
      ],
    },
  };
  server.use(
    http.get("*/api/v1/tasks", () => HttpResponse.json({ items: [task], next_cursor: null })),
    http.get("*/api/v1/tasks/:id", () => HttpResponse.json(task)),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const amount =
    "<¥0.0001 · 人工按上限核账（估算） · 待对账 / 1.20 USD · 按供应商报告用量计价 1.00 USD · 其他对账调整 0.20 USD";
  const list = within(await screen.findByTestId("tasks-page"));
  await userEvent.click(await list.findByText(amount));
  const summary = within(await screen.findByRole("region", { name: "执行概况" }));
  expect(summary.getByText("费用")).toBeVisible();
  expect(summary.getByText("1,001 Token / —")).toBeVisible();
  expect(summary.getByText(amount)).toBeVisible();
  expect(summary.queryByRole("button", { name: "查看异常记录" })).toBeNull();
  const fee = summary.getByRole("button", { name: /查看调用信息/ });
  fee.focus();
  await userEvent.keyboard("{Enter}");
  const calls = await screen.findByRole("region", { name: "调用信息" });
  await waitFor(() => expect(calls).toHaveFocus());
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(fee).toHaveFocus());
  expect(summary.getByRole("link", { name: "前往处理 · 用量与费用" })).toHaveAttribute(
    "href",
    "/settings/billing?task=" + task.id,
  );
  expect(screen.queryByLabelText("任务状态")).toBeNull();
});

it.each([
  [
    "WAITING_AUTH",
    "analysis_model_unavailable",
    "外部服务",
    "/settings/providers",
    "分析模型暂不可用",
  ],
  ["FAILED", "ASR_CONFIG_CHANGED", "外部服务", "/settings/providers", "转写服务配置已变化"],
  ["FAILED", "OUTPUT_SCHEMA_INVALID", "提示词工程", "/prompts", "输出格式未通过校验"],
  ["FAILED", "ASR_INPUT_INVALID", "直播详情", "/live/" + taskFixture.id, "转写输入无效"],
])("按 %s 的 %s 提供已登记的处理入口", async (state, reason, destination, href, description) => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        kind: "live_segment.asr",
        state,
        reason,
        context: { live_session_id: taskFixture.id },
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const status = await screen.findByLabelText("任务状态");
  expect(status).toHaveTextContent(description);
  expect(status).not.toHaveTextContent("平台授权");
  expect(within(status).getByRole("link", { name: "前往处理 · " + destination })).toHaveAttribute(
    "href",
    href,
  );
});

it("平台授权仅打开现有面板，关闭后仍在任务详情", async () => {
  const user = userEvent.setup();
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        kind: "douyin.live",
        state: "WAITING_AUTH",
        reason: "platform_authorization_required",
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  await user.click(await screen.findByRole("button", { name: "前往处理 · 平台授权" }));
  expect(await screen.findByRole("dialog", { name: "平台授权" })).toBeVisible();
  await user.keyboard("{Escape}");
  expect(window.location.pathname).toBe("/tasks/" + taskFixture.id);
});

it("账单待对账优先于重试计划，忽略旧尝试的错误", async () => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        kind: "live_segment.correct",
        state: "RETRY_WAITING",
        attempt_no: 2,
        reason: "CORRECTION_FAILED",
        context: {
          bills: [
            { amount: null, currency: "CNY", unknown: true, pending: false, estimated: false },
          ],
        },
      }),
    ),
    http.get(endpoint + "/attempts", () =>
      HttpResponse.json({
        items: [{ id: "older", attempt_no: 1, state: "FAILED", error_code: "PROMPT_NOT_FOUND" }],
        next_cursor: null,
      }),
    ),
  );
  renderDetail();
  const status = await screen.findByLabelText("任务状态");
  expect(status).toHaveTextContent("核对费用");
  expect(status).not.toHaveTextContent(/最早重试|自动重试|提示词工程/);
  expect(within(status).getByRole("link")).toHaveAttribute(
    "href",
    "/settings/billing?task=" + taskFixture.id,
  );
});

it.each([null, "../settings/providers"])(
  "未提供可见场次时保留安全错误码，不构造占位页或任意链接（%s）",
  async (session) => {
    const user = userEvent.setup();
    server.use(
      http.get(endpoint, () =>
        HttpResponse.json({
          ...taskFixture,
          content_id: taskFixture.id,
          state: "FAILED",
          reason: "UNRECOGNIZED_CODE",
          attempt_no: 1,
          context: { live_session_id: session },
        }),
      ),
      http.get(endpoint + "/attempts", () =>
        HttpResponse.json({
          items: [
            {
              id: "latest",
              attempt_no: 1,
              state: "FAILED",
              error_code: "https://invalid.example/private",
            },
          ],
          next_cursor: null,
        }),
      ),
    );
    renderDetail();
    const detail = await screen.findByTestId("task-detail-page");
    expect(detail).toHaveTextContent("UNRECOGNIZED_CODE");
    expect(within(detail).queryByRole("link")).toBeNull();
    await user.click(screen.getByRole("button", { name: "更多详情" }));
    const drawer = within(await screen.findByRole("dialog", { name: "更多详情" }));
    expect(drawer.getByRole("region", { name: "执行记录" })).toBeVisible();
    expect(drawer.queryByText(/invalid\.example/)).not.toBeInTheDocument();
  },
);

it("模拟调用结果未知时不引导核对真实账单", async () => {
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        kind: "ai.fake",
        state: "RETRY_WAITING",
        reason: "unknown_external_side_effect",
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const status = await screen.findByLabelText("任务状态");
  expect(status).toHaveTextContent("模拟用量和费用不计入实际统计");
  expect(status).not.toHaveTextContent("最早重试");
  expect(within(status).queryByRole("link")).toBeNull();
});

const report: ApiSchemas["LiveTranscriptSummary"] = {
  session_id: "00000000-0000-4000-8000-000000000222",
  content_id: "00000000-0000-4000-8000-000000000333",
  task_id: "00000000-0000-4000-8000-000000000444",
  version: "f".repeat(64),
  title: "本场正式报告",
  brief: { heading: "概览", text: "追溯至本场逐字稿。", anchor_ids: [] },
  sections: [],
  citations: [],
  gaps: [],
  limitations: [],
  transcribed_bps: null,
  partial: true,
  simulated: false,
};
const reportEndpoint = "*/api/v1/contents/" + report.content_id + "/live-summary";
const excerpt = "第一句原文。";
const excerptDetail = {
  version_id: null,
  title: "逐字稿摘录",
  brief: "原文摘录：" + excerpt,
  sections: [{ heading: "逐字稿原文", text: excerpt + "\n后续原文。" }],
  text: "逐字稿摘录\n\n原文摘录：" + excerpt + "\n\n逐字稿原文\n" + excerpt + "\n后续原文。",
  edits: null,
  source_text: null,
};
const chapter = {
  ...taskFixture,
  state: "SUCCESS",
  kind: "live.summary",
  content_id: report.content_id,
  reason: "SUMMARY_CITATIONS_MISSING",
  progress: 0.45,
  context: {
    live_session_id: report.session_id,
    content_title: "本场标题",
    creator_name: "测试博主",
    scope: "分章整理 · 已处理 7/7 页 · 本地摘录",
    platform: "bilibili",
    sequence: 0,
    playback_start_ms: 1,
    result_detail: excerptDetail,
    result_summary: "逐字稿摘录",
    result_preview: excerptDetail.brief,
    simulated: false,
    bills: [],
  },
} satisfies ApiSchemas["Task"];

it("分章只定位同场总结，正式发布保留版本核对，缺少可读报告与归属冲突均不跳转", () => {
  expect(liveResultTarget(chapter)).toBeNull();
  expect(taskLiveLink(chapter, report)?.state).toStrictEqual({
    taskSession: report.session_id,
    livePanel: "总结",
  });
  for (const invalid of [
    null,
    { ...report, session_id: taskFixture.id },
    { ...report, content_id: taskFixture.id },
    { ...report, task_id: null },
    { ...report, task_id: chapter.id },
    { ...report, brief: { ...report.brief, text: " " } },
  ])
    expect(taskLiveLink(chapter, invalid)).toBeNull();
  const version = "00000000-0000-4000-8000-000000000456";
  const formal = {
    ...chapter,
    reason: null,
    result_version_ids: [version],
    context: { ...chapter.context, result_detail: { ...excerptDetail, version_id: version } },
  };
  expect(taskLiveLink(formal, { ...report, task_id: formal.id })?.state).toMatchObject({
    taskSession: report.session_id,
    livePanel: "总结",
    taskOriginId: formal.id,
  });
  expect(taskLiveLink({ ...formal, result_version_ids: [taskFixture.id] }, report)).toBeNull();
});

it("补齐 7/7 页后无历史误告警，返回和阅读分开，复制去重且原文可查", async () => {
  const user = userEvent.setup();
  server.use(
    http.get(reportEndpoint, () => HttpResponse.json(report)),
    http.get(endpoint, () => HttpResponse.json(chapter)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  window.history.replaceState(
    {},
    "",
    "/tasks/" + chapter.id + "?from=live&live_session_id=" + report.session_id,
  );
  render(<App />);
  const link = await screen.findByRole("link", { name: "查看整场总结" });
  expect(link).toHaveAttribute("href", "/live/" + report.session_id);
  expect(link.querySelector("svg.lucide-file-text")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "返回直播" })).toHaveAttribute(
    "href",
    "/live/" + report.session_id,
  );
  expect(screen.getByText(chapter.context.scope)).toBeVisible();
  expect(screen.getByText("已完成")).toBeVisible();
  expect(screen.queryByLabelText("任务状态")).toBeNull();
  const outputs = within(screen.getByRole("region", { name: "实际处理结果" }));
  expect(outputs.queryByText(excerptDetail.brief)).toBeNull();
  await user.click(outputs.getByRole("button", { name: "复制总结正文" }));
  expect(await navigator.clipboard.readText()).toBe(
    "逐字稿摘录\n\n逐字稿原文\n" + excerpt + "\n后续原文。",
  );
  await user.click(outputs.getByRole("button", { name: "查看原始结果" }));
  expect(outputs.getByText(excerptDetail.brief)).toBeVisible();
});

it("未发布时只保留直播入口，缺页数量原样显示，不同的摘录不删除", async () => {
  let queried = false;
  const scope = "分章整理 · 已处理 6/7 页 · 本地摘录";
  const brief = "原文摘录：不同的事实。";
  server.use(
    http.get(reportEndpoint, () => {
      queried = true;
      return new HttpResponse(null, { status: 204 });
    }),
    http.get(endpoint, () =>
      HttpResponse.json({
        ...chapter,
        state: "FAILED",
        context: { ...chapter.context, scope, result_detail: { ...excerptDetail, brief } },
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  expect(await screen.findByText(scope)).toBeVisible();
  await waitFor(() => expect(queried).toBe(true));
  expect(screen.getByText(brief)).toBeVisible();
  expect(screen.getByRole("link", { name: "本场标题" })).toHaveAttribute(
    "href",
    "/live/" + report.session_id,
  );
  expect(screen.queryByRole("link", { name: "查看整场总结" })).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent("任务执行失败");
});

it("总结详情展示本步正文，并可进入直播总结页签", async () => {
  const user = userEvent.setup();
  const live = report.session_id;
  const task = {
    ...taskFixture,
    kind: "live.summary",
    content_id: "00000000-0000-4000-8000-000000000333",
    state: "SUCCESS",
    progress: 1,
    attempt_no: 1,
    context: {
      content_title: "李大霄正在直播",
      creator_name: "李大霄",
      platform: "douyin",
      live_session_id: live,
      scope: "整场 · 补充",
      result_summary: "办公室相配与表态顾虑的补充",
      result_preview: "办公室宜与身份相称。",
      result_detail: {
        version_id: null,
        text: "办公室相配与表态顾虑的补充\n\n办公室宜与身份相称。\n\n要点｜办公室相配\n办公室不必金碧辉煌。",
        source_text: null,
        edits: null,
        title: "办公室相配与表态顾虑的补充",
        brief: "办公室宜与身份相称。",
        sections: [{ heading: "要点｜办公室相配", text: "办公室不必金碧辉煌。" }],
      },
      simulated: false,
    },
  };
  server.use(
    http.get(reportEndpoint, () => HttpResponse.json(report)),
    http.get(endpoint, () => HttpResponse.json(task)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const header = (await screen.findByTestId("task-detail-page")).querySelector("header");
  if (!header) throw new Error("任务详情应有页头");
  const action = await within(header).findByRole("link", { name: "查看整场总结" });
  const liveTitle = within(header).getByRole("heading", { name: "李大霄正在直播", level: 1 });
  expect(within(liveTitle).queryByRole("link")).toBeNull();
  expect(action).toHaveAttribute("href", `/live/${live}`);
  expect(header).toHaveTextContent("整场 · 补充");
  const outputs = within(screen.getByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByText("本步产出")).toBeVisible();
  expect(outputs.getByRole("heading", { name: "办公室相配与表态顾虑的补充" })).toBeVisible();
  expect(outputs.getByText("办公室宜与身份相称。")).toBeVisible();
  expect(outputs.getByRole("heading", { name: "要点｜办公室相配" })).toBeVisible();
  expect(outputs.getByText("办公室不必金碧辉煌。")).toBeVisible();
  expect(outputs.queryByText("暂无可展示的结果")).toBeNull();
  await user.click(outputs.getByRole("button", { name: "复制总结正文" }));
  expect(await navigator.clipboard.readText()).toBe(task.context.result_detail.text);
  expect(outputs.queryByRole("link", { name: "查看整场总结" })).toBeNull();
});

it("总结失败优先展示中文原因，悬停保留错误码，账单和尝试次数同行", async () => {
  const items = ["INVALID_ANALYSIS", "SUMMARY_TRUNCATED"].map((reason) => ({
    ...taskFixture,
    id: reason,
    kind: "live.summary",
    state: "FAILED",
    attempt_no: 4,
    reason,
    context: {
      bills: [
        { currency: "CNY", amount: "0.068668", estimated: false, pending: false, unknown: false },
      ],
    },
  }));
  server.use(http.get("*/api/v1/tasks", () => HttpResponse.json({ items, next_cursor: null })));
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  expect(await list.findByText("分析输入或引用未通过校验")).toHaveAttribute(
    "title",
    expect.stringContaining("INVALID_ANALYSIS"),
  );
  expect(list.getByText("总结输出达到长度上限")).toHaveAttribute(
    "title",
    expect.stringContaining("SUMMARY_TRUNCATED"),
  );
  for (const row of list.getAllByRole("link")) {
    expect(row).toHaveTextContent("下播整场总结");
    expect(within(row).getByText("4 次尝试").parentElement).toHaveTextContent("¥0.0687");
  }
});

it("直播来源保留录制中断，失败、已完成和已取消分别向服务端筛选", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  const sessionId = "00000000-0000-4000-8000-000000000222";
  server.use(
    http.get("*/api/v1/live-sessions/:id", () =>
      HttpResponse.json({
        ...originLive(sessionId),
        session_state: "CLOSED",
        platform_state: "OFFLINE",
        recording_state: "INTERRUPTED",
        recording_stop_reason: "FAILURE",
        ended_at: "2026-12-18T03:37:00Z",
      }),
    ),
    http.get("*/api/v1/tasks", ({ request }) => {
      const query = new URL(request.url).searchParams;
      requests.push(query);
      const items =
        query.get("states") === "FAILED"
          ? [
              "SUMMARY_CITATIONS_MISSING",
              "READING_LAYOUT_INPUT_CHANGED",
              "EXECUTION_EXCEPTION",
            ].map((reason) => ({ ...taskFixture, id: reason, state: "FAILED", reason }))
          : [];
      return HttpResponse.json({ items, total_count: items.length, next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/tasks?live_session_id=" + sessionId + "&state=failed");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  expect(await list.findByText("已结束 · 录制中断")).toBeVisible();
  expect(await list.findByText(/失败列表包含历史失败/)).toBeVisible();
  expect(list.getByText(/分章未引用全部原文/)).toBeVisible();
  expect(list.getByText(/旧分段未生效/)).toBeVisible();
  expect(list.getByText("任务执行异常")).toHaveAttribute(
    "title",
    expect.stringContaining("EXECUTION_EXCEPTION"),
  );
  const filters = within(list.getByRole("group", { name: "状态筛选" }));
  expect(filters.queryByText("部分完成")).toBeNull();
  for (const [name, state] of [
    ["已完成", "SUCCESS"],
    ["已取消", "CANCELLED"],
  ] as const) {
    await user.click(filters.getByRole("button", { name }));
    await waitFor(() => expect(requests.at(-1)?.get("states")).toBe(state));
    expect(list.queryByText(/失败列表包含历史失败/)).toBeNull();
    expect(requests.at(-1)?.get("live_session_id")).toBe(sessionId);
  }
});

it("从直播处理进度带入场次、类型和未恢复失败筛选", async () => {
  const requests: URLSearchParams[] = [];
  const sessionId = "00000000-0000-4000-8000-000000000222";
  server.use(
    http.get("*/api/v1/live-sessions/:id", ({ params }) =>
      HttpResponse.json(originLive(String(params.id))),
    ),
    http.get("*/api/v1/tasks", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: [taskFixture], next_cursor: null, total_count: 1 });
    }),
  );
  window.history.replaceState(
    {},
    "",
    "/tasks?live_session_id=" + sessionId + "&kind=live_segment.asr&state=failed&unrecovered=1",
  );
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const origin = await list.findByRole("region", { name: "来自直播的本场筛选" });
  expect(origin).toHaveTextContent("来自直播");
  expect(await within(origin).findByText("盘后复盘与下周市场展望")).toBeVisible();
  expect(origin).toHaveTextContent("抖音");
  expect(origin).toHaveTextContent("海风说财经");
  expect(origin).toHaveTextContent("直播中");
  expect(origin).toHaveTextContent("开播 2026/12/18 11:00");
  expect(origin).toHaveTextContent("#00000000");
  expect(origin).not.toHaveTextContent("本场直播 #00000000");
  expect(origin).toHaveTextContent("未恢复失败");
  expect(within(origin).getByRole("link", { name: "返回直播" })).toHaveAttribute(
    "href",
    `/live/${sessionId}`,
  );
  expect(within(origin).queryByText("分片 #12")).toBeNull();
  expect(list.queryByText("本场直播 #00000000 · 未恢复失败")).toBeNull();
  expect(list.getByLabelText("任务类型筛选")).toHaveValue("live_segment.asr");
  await waitFor(() => expect(requests.at(-1)?.get("live_session_id")).toBe(sessionId));
  expect(requests.at(-1)?.get("kind")).toBe("live_segment.asr");
  expect(requests.at(-1)?.get("states")).toBe("FAILED");
  expect(requests.at(-1)?.get("unrecovered")).toBe("true");
  const user = userEvent.setup();
  await user.click(within(origin).getByRole("button", { name: "清除本场" }));
  await waitFor(() => {
    const latest = requests.at(-1);
    expect(latest?.has("live_session_id")).toBe(false);
    expect(latest?.has("kind")).toBe(false);
    expect(latest?.has("states")).toBe(false);
    expect(latest?.has("unrecovered")).toBe(false);
  });
  expect(list.queryByRole("region", { name: "来自直播的本场筛选" })).toBeNull();
  expect(list.getByLabelText("任务类型筛选")).toHaveValue("");
  expect(
    within(list.getByRole("group", { name: "状态筛选" })).getByRole("button", { name: "全部" }),
  ).toHaveAttribute("aria-pressed", "true");
});

it("从逐字稿带入本场分片筛选", async () => {
  const requests: URLSearchParams[] = [];
  const sessionId = "00000000-0000-4000-8000-000000000222";
  server.use(
    http.get("*/api/v1/live-sessions/:id", ({ params }) =>
      HttpResponse.json(originLive(String(params.id))),
    ),
    http.get("*/api/v1/tasks", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: [taskFixture], next_cursor: null, total_count: 1 });
    }),
  );
  window.history.replaceState({}, "", "/tasks?live_session_id=" + sessionId + "&sequence=12");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const origin = await list.findByRole("region", { name: "来自直播的本场筛选" });
  expect(await within(origin).findByText("盘后复盘与下周市场展望")).toBeVisible();
  expect(origin).toHaveTextContent("#00000000");
  expect(within(origin).getByText("分片 #12", { exact: true })).toBeVisible();
  expect(within(origin).queryByText("未恢复失败")).toBeNull();
  expect(within(origin).getByRole("link", { name: "返回直播" })).toHaveAttribute(
    "href",
    `/live/${sessionId}`,
  );
  await waitFor(() => expect(requests.at(-1)?.get("sequence")).toBe("12"));
  expect(requests.at(-1)?.get("live_session_id")).toBe(sessionId);
});

it("逐个撤销分片和未恢复筛选，保留场次、类型、失败和关键词", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  const sessionId = "00000000-0000-4000-8000-000000000222";
  server.use(
    http.get("*/api/v1/live-sessions/:id", () => HttpResponse.json(originLive(sessionId))),
    http.get("*/api/v1/tasks", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: [taskFixture], next_cursor: null, total_count: 1 });
    }),
  );
  window.history.replaceState(
    {},
    "",
    "/tasks?live_session_id=" +
      sessionId +
      "&kind=live_segment.asr&state=failed&unrecovered=1&sequence=0",
  );
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await user.type(list.getByLabelText("搜索任务"), "海风");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toEqual("海风"));
  expect(await list.findByText("筛选结果 1 项")).toBeVisible();
  await user.click(list.getByRole("button", { name: "清除「分片 #0」筛选" }));
  await waitFor(() => expect(requests.at(-1)?.has("sequence")).toBe(false));
  expect(requests.at(-1)?.get("unrecovered")).toBe("true");
  await user.click(list.getByRole("button", { name: "清除「未恢复失败」筛选" }));
  await waitFor(() => expect(requests.at(-1)?.has("unrecovered")).toBe(false));
  expect(requests.at(-1)?.get("states")).toBe("FAILED");
  expect(requests.at(-1)?.get("live_session_id")).toBe(sessionId);
  expect(requests.at(-1)?.get("kind")).toBe("live_segment.asr");
  expect(requests.at(-1)?.get("q")).toBe("海风");
  expect(await list.findByText(/失败列表包含历史失败/)).toBeVisible();
  await user.click(list.getByRole("button", { name: "清除本场" }));
  await waitFor(() => expect(requests.at(-1)?.has("live_session_id")).toBe(false));
  expect(requests.at(-1)?.get("q")).toBe("海风");
});

it("从空结果查看本场全部任务，保留来源和视图，不在其他场次搜索", async () => {
  const user = userEvent.setup();
  const sessionId = "00000000-0000-4000-8000-000000000222";
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/live-sessions/:id", () => HttpResponse.json({}, { status: 403 })),
    http.get("*/api/v1/tasks", ({ request }) => {
      const query = new URL(request.url).searchParams;
      requests.push(query);
      const items = query.has("kind") || query.has("q") ? [] : [taskFixture];
      return HttpResponse.json({ items, next_cursor: null, total_count: items.length });
    }),
  );
  window.history.replaceState(
    {},
    "",
    "/tasks?live_session_id=" +
      sessionId +
      "&state=failed&kind=live_segment.asr&sequence=12&unrecovered=1",
  );
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const origin = within(await list.findByRole("region", { name: "来自直播的本场筛选" }));
  expect(await origin.findByRole("button", { name: "重试本场直播信息" })).toBeVisible();
  expect(origin.getByTitle(sessionId)).toHaveTextContent("#00000000");
  await user.click(list.getByRole("button", { name: "平铺" }));
  await user.type(list.getByLabelText("搜索任务"), "海风");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("海风"));
  const previous = requests.length;
  await user.click(await list.findByRole("button", { name: "查看本场全部任务" }));
  expect(await list.findByText("本场共 1 项")).toBeVisible();
  expect(list.getByLabelText("搜索任务")).toHaveValue("");
  expect(list.getByRole("button", { name: "平铺" })).toHaveAttribute("aria-pressed", "true");
  expect(location.search).toBe("?live_session_id=" + sessionId);
  expect(requests.slice(previous).map((params) => Object.fromEntries(params))).toEqual([
    { live_session_id: sessionId, limit: "25", include_summary: "true" },
  ]);
});

it("精确状态移除后仍在进行中组，只加载有效的任务类型", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/tasks", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: [], next_cursor: null, total_count: 0 });
    }),
  );
  window.history.replaceState({}, "", "/tasks?state=WAITING_AUTH&kind=constructor");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await waitFor(() => expect(requests.at(-1)?.get("state")).toBe("WAITING_AUTH"));
  expect(requests.at(-1)?.has("kind")).toBe(false);
  await user.click(list.getByRole("button", { name: "清除「等待授权」筛选" }));
  await waitFor(() =>
    expect(requests.at(-1)?.get("states")).toBe(taskStatesForFilter("active").join(",")),
  );
  expect(requests.at(-1)?.has("state")).toBe(false);
});

it("任务中心不再提供最终时间轴筛选项", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/tasks", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: [taskFixture], total_count: 1, next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await user.selectOptions(list.getByLabelText("任务类型筛选"), "live");
  await waitFor(() =>
    expect((requests.at(-1)?.get("kinds") ?? "").split(",")).toEqual(taskKindsForFilter("live")),
  );
  expect(taskKindsForFilter("live")).toEqual([
    "live_segment.asr",
    "live_segment.correct",
    "transcript.reading_layout",
    "live.topics",
    "live.summary",
  ]);
});

it.each([
  ["from=live", true],
  ["", false],
  ["from=live&from=notice", false],
  ["from=live&live_session_id=invalid", false],
  ["from=live&next=other", false],
] as const)("仅在明确来自直播时提供返回直播，来源参数=%s", async (origin, fromLive) => {
  const sessionId = "00000000-0000-4000-8000-000000000282";
  const task = {
    ...taskFixture,
    kind: "live.topics",
    state: "SUCCESS" as const,
    result_version_ids: ["00000000-0000-4000-8000-000000000283"],
    context: {
      bills: [],
      content_title: "盘后复盘与下周市场展望",
      creator_name: "海风说财经",
      platform: "douyin" as const,
      live_session_id: sessionId,
      playback_start_ms: 60000,
      sequence: 2,
      scope: null,
      result_summary: null,
      result_preview: "本次登记版本包含 1 个主题节点",
      result_detail: {
        version_id: "00000000-0000-4000-8000-000000000283",
        text: "00:01:00.000–00:02:00.000 · 大盘观察\n指数午后回升。",
        source_text: null,
        edits: null,
        title: "实时主题时间轴",
        brief: "本次登记版本包含 1 个主题节点",
        sections: [{ heading: "00:01:00.000–00:02:00.000 · 大盘观察", text: "指数午后回升。" }],
      },
      simulated: false,
    },
  };
  server.use(
    http.get(endpoint, () => HttpResponse.json(task)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  window.history.replaceState(
    {},
    "",
    `/tasks/${task.id}` + (origin ? `?live_session_id=${sessionId}&${origin}` : ""),
  );
  render(<App />);
  const header = (await screen.findByTestId("task-detail-page")).querySelector("header");
  if (!header) throw new Error("任务详情应有页头");
  const back = within(header).queryByRole("link", { name: "返回直播" });
  if (fromLive) expect(back).toHaveAttribute("href", `/live/${sessionId}`);
  else expect(back).toBeNull();
  const title = within(header).getByRole("heading", { name: "盘后复盘与下周市场展望", level: 1 });
  expect(within(title).queryByRole("link")).toBeNull();
  expect(within(header).getByRole("link", { name: "定位时间轴" })).toHaveAttribute(
    "href",
    `/live/${sessionId}`,
  );
  const outputs = within(screen.getByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByRole("heading", { name: "实时主题时间轴" })).toBeVisible();
  expect(outputs.getByText("指数午后回升。")).toBeVisible();
});

it("没有可核验结果目标时由直播标题承担所属直播入口", async () => {
  const sessionId = "00000000-0000-4000-8000-000000000292";
  const task = {
    ...taskFixture,
    kind: "live.topics",
    state: "SUCCESS" as const,
    result_version_ids: [],
    context: {
      bills: [],
      content_title: "盘后复盘与下周市场展望",
      creator_name: "海风说财经",
      platform: "douyin" as const,
      live_session_id: sessionId,
      playback_start_ms: null,
      sequence: null,
      scope: null,
      result_summary: null,
      result_preview: null,
      result_detail: null,
      simulated: false,
    },
  };
  server.use(
    http.get(endpoint, () => HttpResponse.json(task)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const header = (await screen.findByTestId("task-detail-page")).querySelector("header");
  if (!header) throw new Error("任务详情应有页头");
  const titleLink = within(header).getByRole("link", { name: "盘后复盘与下周市场展望" });
  expect(titleLink).toHaveAttribute("href", `/live/${sessionId}`);
  expect(titleLink).toHaveAttribute("title", "打开对应直播详情");
  expect(titleLink).toHaveClass("text-accent", "underline");
  expect(titleLink.querySelector("svg")).toBeVisible();
  expect(within(header).queryByRole("link", { name: "定位时间轴" })).toBeNull();
  act(() => {
    window.history.pushState(
      {},
      "",
      "/tasks/" + taskFixture.id + "?from=live&live_session_id=" + sessionId,
    );
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  const back = await screen.findByRole("link", { name: "返回直播" });
  expect(back).toHaveAttribute("href", "/live/" + sessionId);
  expect(screen.queryByRole("link", { name: "盘后复盘与下周市场展望" })).toBeNull();
});

it("旧时间轴按阅读文案展示和复制，保留带时间的原文摘录及原始结果", async () => {
  const user = userEvent.setup();
  const sections = [
    {
      heading: "00:00:00–00:01:00 · 主播谈成交量",
      text: "本窗主播提到放量，未给出具体指数、标的或口径。",
    },
    { heading: "00:01:00.005–未定 · 逐字稿摘录（主题待重建）", text: "主播说本窗。" },
  ];
  const text = sections.map((row) => [row.heading, row.text].join("\n")).join("\n\n");
  const task = {
    ...taskFixture,
    kind: "live.topics",
    state: "SUCCESS",
    context: {
      ...taskFixture.context,
      result_detail: {
        version_id: null,
        text,
        sections,
        title: "实时主题时间轴",
        brief: "本次登记版本包含 2 个主题节点",
        source_text: null,
        edits: null,
      },
    },
  };
  server.use(
    http.get(endpoint, () => HttpResponse.json(task)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const outputs = within(await screen.findByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByText("博主提到放量。")).toBeVisible();
  expect(outputs.getByText("主播说本窗。")).toBeVisible();
  await user.click(outputs.getByRole("button", { name: "复制总结正文" }));
  expect(await navigator.clipboard.readText()).toBe(
    "00:00:00–00:01:00 · 博主谈成交量\n博主提到放量。\n\n00:01:00.005–未定 · 逐字稿摘录（主题待重建）\n主播说本窗。",
  );
  await user.click(outputs.getByRole("button", { name: "查看原始结果" }));
  await user.click(outputs.getByRole("button", { name: "复制总结正文" }));
  expect(await navigator.clipboard.readText()).toBe(text);
});

it("任务列表只统一生成总结的称谓，校对结果保留原话", async () => {
  const items = ["live.summary", "live_segment.correct"].map((kind, index) => ({
    ...taskFixture,
    kind,
    id: "row-" + String(index),
    state: "SUCCESS",
    context: {
      ...taskFixture.context,
      result_summary: null,
      result_preview: "本窗主播表示暂不增持。",
    },
  }));
  server.use(http.get("*/api/v1/tasks", () => HttpResponse.json({ items, next_cursor: null })));
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  expect(await list.findByText("博主表示暂不增持。")).toBeVisible();
  expect(list.getByText("本窗主播表示暂不增持。")).toBeVisible();
});

it("旧重建结果中的逐字稿原话不重复展示或改写", async () => {
  const text = "本窗主播说。";
  const title = "重建 1 个主题";
  const task = {
    ...taskFixture,
    kind: "live.summary",
    state: "SUCCESS",
    context: {
      ...taskFixture.context,
      result_summary: title,
      result_preview: text,
      result_detail: {
        version_id: null,
        text: [title, text, "逐字稿摘录\n" + text].join("\n\n"),
        sections: [{ heading: "逐字稿摘录", text }],
        title,
        brief: text,
        source_text: null,
        edits: null,
      },
    },
  };
  server.use(
    http.get(endpoint, () => HttpResponse.json(task)),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  renderDetail();
  const outputs = within(await screen.findByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByText(text)).toBeVisible();
  expect(outputs.queryByText("博主说。")).toBeNull();
});

const liveOrigin = "00000000-0000-4000-8000-000000000222";

it.each([true, false])("清空普通任务筛选保留场次与第零分片，有匹配=%s", async (found) => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/live-sessions/:id", () => HttpResponse.json(originLive(liveOrigin))),
    http.get("*/api/v1/tasks", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      const items = found || !params.has("sequence") ? [taskFixture] : [];
      return HttpResponse.json({ items, total_count: items.length, next_cursor: null });
    }),
  );
  window.history.replaceState(
    {},
    "",
    `/tasks?live_session_id=${liveOrigin}&sequence=0&kind=live_segment.asr&state=failed&unrecovered=1`,
  );
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await user.type(list.getByLabelText("搜索任务"), "样本");
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe("样本"));
  const count = requests.length;
  await user.click(await list.findByRole("button", { name: "清除筛选" }));
  await waitFor(() => expect(requests.length).toBeGreaterThan(count));
  expect(requests.slice(count).map((p) => Object.fromEntries(p))).toEqual([
    { limit: "25", include_summary: "true", live_session_id: liveOrigin, sequence: "0" },
  ]);
  expect(list.getByLabelText("搜索任务")).toHaveValue("");
  expect(list.getByLabelText("任务类型筛选")).toHaveValue("");
  expect(list.getByRole("region", { name: "来自直播的本场筛选" })).toHaveTextContent("分片 #0");
  expect(location.search).toBe(`?live_session_id=${liveOrigin}&sequence=0`);
  expect(list.queryByRole("button", { name: "清除筛选" })).toBeNull();
  if (!found) {
    await user.click(await list.findByRole("button", { name: "查看本场全部任务" }));
    await waitFor(() => expect(location.search).toBe(`?live_session_id=${liveOrigin}`));
    expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({
      limit: "25",
      include_summary: "true",
      live_session_id: liveOrigin,
    });
  }
});

it("本场任务分组和平铺只为已核验的同场业务任务保留直播返回入口", async () => {
  const user = userEvent.setup();
  const task = {
    ...taskFixture,
    kind: "live_segment.asr",
    content_id: originLive(liveOrigin).content_id,
    context: {
      live_session_id: liveOrigin,
      content_title: "盘后复盘与下周市场展望",
      sequence: 0,
      bills: [],
    },
  };
  const items = [
    task,
    { ...task, id: "same" },
    { ...task, id: "other", context: { ...task.context, live_session_id: taskFixture.id } },
    { ...task, id: "review", kind: "prompt.test.correction" },
    { ...task, id: "missing", context: null },
  ];
  server.use(
    http.get("*/api/v1/live-sessions/:id", () => HttpResponse.json(originLive(liveOrigin))),
    http.get("*/api/v1/tasks", () =>
      HttpResponse.json({ items, total_count: items.length, next_cursor: null }),
    ),
    http.get("*/api/v1/tasks/:id", () => HttpResponse.json(task)),
    http.get("*/api/v1/tasks/:id/attempts", () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", `/tasks?live_session_id=${liveOrigin}`);
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const links = () => list.getAllByRole("link").map((link) => link.getAttribute("href"));
  const scoped = (id: string) => `/tasks/${id}?from=live&live_session_id=${liveOrigin}`;
  const expected = [
    scoped(task.id),
    scoped("same"),
    "/tasks/other",
    "/tasks/review",
    "/tasks/missing",
  ];
  await waitFor(() => expect(links()).toEqual(expect.arrayContaining(expected)));
  await user.click(list.getByRole("button", { name: "平铺" }));
  expect(links()).toEqual(expect.arrayContaining(expected));
  const link = list
    .getAllByRole("link")
    .find((row) => row.getAttribute("href") === scoped(task.id));
  if (!link) throw Error("缺少带场次的任务链接");
  await user.click(link);
  expect(await screen.findByRole("link", { name: "返回直播" })).toHaveAttribute(
    "href",
    "/live/" + liveOrigin,
  );
  window.history.back();
  const back = within(await screen.findByTestId("tasks-page"));
  await user.click(await back.findByRole("button", { name: "清除本场" }));
  await waitFor(() =>
    expect(back.getAllByRole("link").map((row) => row.getAttribute("href"))).toContain(
      "/tasks/" + task.id,
    ),
  );
});

it.each([
  "live_session_id=错误",
  "sequence=0",
  `live_session_id=${liveOrigin}&sequence=-1`,
  `live_session_id=${liveOrigin}&live_session_id=${taskFixture.id}`,
  `live_session_id=${liveOrigin}&sequence=0&sequence=1`,
])("来源无效不自动查询全部任务 · %s", async (search) => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/tasks", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: [], next_cursor: null, total_count: 0 });
    }),
  );
  window.history.replaceState({}, "", "/tasks?" + search);
  render(<App />);
  const remove = await screen.findByRole("button", { name: "移除无效范围" });
  expect(requests).toHaveLength(0);
  await user.click(remove);
  await waitFor(() => expect(requests).toHaveLength(1));
  expect(location.search).toBe("");
});

it("按需查看历史核验，待核总数保留已补交，明确提示无需处理", async () => {
  render(
    <TaskSummaryBar
      summary={{
        active: 0,
        waiting: 0,
        attention: 1,
        partial: 0,
        completed_today: 0,
        recovered: 0,
        reconciling: 9,
        delivered_pending: 8,
        delivery_pending: 1,
        billing_pending: 0,
        other_pending: 0,
      }}
      focus={undefined}
      onChange={() => {}}
    />,
  );
  const user = userEvent.setup();
  const toggle = screen.getByRole("button", { name: "全部统计" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByLabelText("历史任务核验")).toBeNull();
  toggle.focus();
  await user.keyboard("{Enter}");
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  const stats = screen.getByLabelText("历史任务核验");
  for (const value of ["待核总数9", "交付待核1", "费用待核0", "已补交待核8", "其他待核0"])
    expect(stats).toHaveTextContent(value);
  expect(screen.getByText(/已补交待核仅保留/)).toBeVisible();
  await user.keyboard(" ");
  expect(screen.queryByLabelText("历史任务核验")).toBeNull();
  expect(toggle).toHaveFocus();
});

it.each([true, false])(
  "批量归档限当前页可处理项，逐项带校验版本，冲突后停止 %s",
  async (conflict) => {
    const user = userEvent.setup();
    const sent: string[] = [];
    const rows = Array.from({ length: 5 }, (_, i) => ({
      ...taskFixture,
      id: String(i + 1).repeat(8) + "-0000-4000-8000-000000000001",
      kind: "prompt.test.summary",
      state: "FAILED",
      reason: i === 3 ? "PROMPT_REVIEW_UNKNOWN_USAGE" : "PROMPT_REVIEW_INCOMPLETE",
      context: {
        review_tag: "tag" + String(i),
        archived: i === 4,
        exception_status: "REPROCESS",
        content_title: "评测样本" + String(i),
      },
    }));
    server.use(
      http.get("*/api/v1/tasks", () =>
        HttpResponse.json({ items: rows, next_cursor: null, total_count: 5 }),
      ),
      http.put("*/api/v1/tasks/:id/exception-review", async ({ params, request }) => {
        const body = (await request.json()) as { archived: boolean };
        sent.push(
          [
            params.id,
            request.headers.get("if-match"),
            request.headers.get("x-csrf-token"),
            body.archived,
          ].join("|"),
        );
        return new HttpResponse(null, { status: conflict && sent.length === 2 ? 412 : 204 });
      }),
    );
    window.history.replaceState({}, "", "/tasks");
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "批量归档" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getAllByRole("checkbox")).toHaveLength(4);
    expect(dialog.getByRole("button", { name: "确认归档 0 项" })).toBeDisabled();
    await user.click(dialog.getByRole("checkbox", { name: /全选本页/ }));
    expect(sent).toHaveLength(0);
    await user.click(dialog.getByRole("button", { name: "确认归档 3 项" }));
    expect(
      await dialog.findByText(conflict ? /已确认归档 1 项/ : /已归档 3 \/ 3 项/),
    ).toBeVisible();
    expect(sent).toEqual(
      rows
        .slice(0, conflict ? 2 : 3)
        .map((r, i) => [r.id, "tag" + String(i), "test-csrf-token", "true"].join("|")),
    );
  },
);

it.each([true, false])(
  "批量人工结案限当前页可处理项，逐项带校验版本，冲突后停止 %s",
  async (conflict) => {
    const user = userEvent.setup();
    const sent: string[] = [];
    const rows = Array.from({ length: 5 }, (_, i) => ({
      ...taskFixture,
      id: String(i + 1).repeat(8) + "-0000-4000-8000-000000000001",
      kind: "prompt.test.summary",
      state: "FAILED",
      reason: "PROMPT_REVIEW_UNKNOWN_USAGE",
      context: {
        closure_tag: "tag" + String(i),
        historical_state: "RECONCILING",
        reconciliation_kind: i === 3 ? "BILLING" : i === 4 ? "CLOSED" : "DELIVERY",
        content_title: "评测样本" + String(i),
      },
    }));
    server.use(
      http.get("*/api/v1/tasks", () =>
        HttpResponse.json({ items: rows, next_cursor: null, total_count: 5 }),
      ),
      http.put("*/api/v1/tasks/:id/exception-review", async ({ params, request }) => {
        const body = (await request.json()) as { archived: boolean };
        expect(body).toEqual({ archived: true, mode: "manual_closure" });
        sent.push(
          [
            params.id,
            request.headers.get("if-match"),
            request.headers.get("x-csrf-token"),
            body.archived,
          ].join("|"),
        );
        return new HttpResponse(null, { status: conflict && sent.length === 2 ? 412 : 204 });
      }),
    );
    window.history.replaceState({}, "", "/tasks");
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "批量人工结案" }));
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getAllByRole("checkbox")).toHaveLength(4);
    expect(dialog.getByRole("button", { name: "确认人工结案 0 项" })).toBeDisabled();
    await user.click(dialog.getByRole("checkbox", { name: /全选本页/ }));
    expect(sent).toHaveLength(0);
    await user.click(dialog.getByRole("button", { name: "确认人工结案 3 项" }));
    expect(
      await dialog.findByText(conflict ? /已确认人工结案 1 项/ : /已人工结案 3 \/ 3 项/),
    ).toBeVisible();
    expect(sent).toEqual(
      rows
        .slice(0, conflict ? 2 : 3)
        .map((r, i) => [r.id, "tag" + String(i), "test-csrf-token", "true"].join("|")),
    );
  },
);
