import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { taskPlatform } from "./taskPresentation";

it("按平台搜索已加载任务，翻页保留搜索，整行可进入详情", async () => {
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
      if (params.get("state") === "FAILED")
        return HttpResponse.json({ items: [], next_cursor: null });
      return HttpResponse.json(
        params.has("cursor")
          ? { items: [dy], next_cursor: null }
          : { items: [bili], next_cursor: "next" },
      );
    }),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const first = await list.findByRole("link", { name: /bilibili.live/ });
  expect(list.queryByRole("button", { name: /刷新/ })).not.toBeInTheDocument();
  expect(list.getAllByText("最近更新").length).toBeGreaterThan(0);
  expect(list.queryByText(/控制状态|北京/)).toBeNull();
  expect(first).toHaveTextContent("35%");
  expect(first).toHaveTextContent("1 次尝试");
  expect(within(first).getByText(`#${bili.id.slice(0, 8)}`)).toHaveAttribute("title", bili.id);
  expect(first).not.toHaveTextContent(bili.id);
  expect(first).toHaveTextContent("2026/12/14 08:00:00");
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
  expect(list.getByText("没有匹配的任务")).toBeVisible();
  await user.click(list.getByRole("button", { name: "加载更多" }));
  const second = await list.findByRole("link", { name: /douyin.live/ });
  expect(second).toHaveAttribute("href", "/tasks/" + dy.id);
  expect(second.querySelector("svg rect[fill='#161823']")).toBeInTheDocument();
  expect(second).toHaveTextContent("已取消");
  expect(second).not.toHaveTextContent("取消中");
  await user.click(list.getByLabelText("清空搜索"));
  expect(list.getAllByRole("link")).toHaveLength(2);
  await user.selectOptions(list.getByLabelText("状态筛选"), "FAILED");
  expect(await list.findByText("当前筛选下没有任务")).toBeVisible();
  expect(list.getByLabelText("状态筛选")).toHaveValue("FAILED");
  await user.click(list.getByRole("button", { name: "清除筛选" }));
  expect(list.getByLabelText("状态筛选")).toHaveValue("");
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
        return HttpResponse.json({ items: [taskFixture], next_cursor: "more" });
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
        next_cursor: null,
      });
    }),
  );
  window.history.replaceState({}, "", "/tasks");
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  const more = await list.findByRole("button", { name: "加载更多" });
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
  expect(first).toBeVisible();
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
  expect(within(header).getByText("ai.fake")).toBeVisible();
  expect(within(header).getByText("#00000000")).toHaveAttribute("title", taskFixture.id);
  await user.click(within(header).getByRole("button", { name: "复制任务 ID" }));
  expect(await navigator.clipboard.readText()).toBe(taskFixture.id);
  expect(header.querySelector(".lucide-bot")?.parentElement).toHaveClass("size-13", "rounded-full");
  const summary = within(screen.getByRole("region", { name: "执行概况" }));
  expect(summary.queryByText("ai.fake")).toBeNull();
  expect(summary.queryByText("AI 模拟任务")).toBeNull();
  expect(summary.getByText("42%")).toBeVisible();
  expect(summary.getByText("最近更新", { exact: true })).toBeVisible();
  expect(summary.getAllByText("2026/12/14 08:00:00")).toHaveLength(2);
  expect(summary.getByText("可调度时间", { exact: true })).toBeVisible();
  const metrics = summary.getByText("最近更新", { exact: true }).closest("dl");
  expect(metrics).toHaveClass("grid-cols-[repeat(auto-fit,minmax(5rem,1fr))]");
  expect(metrics).not.toHaveClass("@3xl:grid-cols-1");
  const outputs = within(screen.getByRole("region", { name: "产出与关联" }));
  expect(outputs.getByText("未关联内容")).toBeVisible();
  expect(outputs.getByText("暂无结果版本")).toBeVisible();
  expect(screen.getByText("第 0 版", { exact: true })).toBeVisible();
  expect(screen.queryByText(/北京/)).toBeNull();
  expect(screen.getByRole("tab", { name: "任务详情 · AI 模拟任务 · #00000000" })).toHaveTextContent(
    "任务详情 · AI 模拟任务",
  );
  expect(screen.queryByRole("button", { name: /刷新/ })).not.toBeInTheDocument();
  expect(await screen.findByText("执行记录加载失败")).toBeVisible();
  expect(screen.queryByText("暂无执行记录")).not.toBeInTheDocument();
  failed = false;
  await user.click(screen.getByRole("button", { name: "重试执行记录" }));
  await user.click(await screen.findByRole("button", { name: "加载更多记录" }));
  await user.click(await screen.findByText(/错误码.*TIMEOUT/));
  expect(screen.getByText("older-id")).toBeVisible();
  expect(screen.getByText("latest-id")).not.toBeVisible();
});

it.each(["取消", "重跑"])("%s 需确认，关闭确认框不会提交", async (label) => {
  const user = userEvent.setup();
  let writes = 0;
  const terminal = label === "重跑";
  server.use(
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        state: terminal ? "SUCCESS" : "RUNNING",
        cancel_allowed: !terminal,
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.post(endpoint + (terminal ? "/rerun" : "/cancel"), () => {
      writes++;
      return HttpResponse.json({ task_id: taskFixture.id });
    }),
  );
  renderDetail();
  const button = await screen.findByRole("button", { name: label });
  expect(screen.queryByRole("button", { name: terminal ? "取消" : "重跑" })).toBeNull();
  await user.click(button);
  await user.keyboard("{Escape}");
  expect(writes).toBe(0);
  await user.click(button);
  await user.click(screen.getByRole("button", { name: "确认" + label }));
  await waitFor(() => expect(writes).toBe(1));
});
