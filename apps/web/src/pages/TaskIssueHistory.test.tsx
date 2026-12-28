import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, expect, it } from "vitest";
import { App } from "../App";
import type { Task } from "../api/tasks";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { recoveryReturn, successorFor, taskStatusInfo } from "./taskPresentation";
import { taskDisplayState } from "./taskGuidance";

beforeAll(async () => {
  await import("./TasksPage");
});
const session = "10000000-0000-4000-8000-000000000001";
const next = "20000000-0000-4000-8000-000000000002";
const ctx = {
  bills: [],
  creator_name: null,
  platform: null,
  scope: null,
  result_summary: null,
  simulated: null,
  live_session_id: session,
  content_title: "异常记录合成场次",
  historical_state: "RECOVERED",
  recovery_task_id: next,
  issue_history: {
    failure_count: 27,
    retry_succeeded: false,
    groups: [
      {
        state: "FAILED",
        code: "MODEL_SCHEMA",
        label: "已收到回复，模型输出结构不符合约定",
        count: 26,
        first_attempt: 1,
        last_attempt: 27,
        first_at: "2026-12-10T01:00:00Z",
        last_at: "2026-12-10T02:00:00Z",
      },
      {
        state: "LOST",
        code: null,
        count: 1,
        first_attempt: 2,
        last_attempt: 2,
        first_at: null,
        last_at: null,
      },
    ],
  },
} satisfies NonNullable<Task["context"]>;
const recovered = {
  ...taskFixture,
  attempt_no: 27,
  kind: "live_segment.correct",
  state: "FAILED",
  reason: "CORRECTION_FAILED",
  missing_inputs: ["旧分片"],
  context: ctx,
} satisfies Task;
const retried = {
  ...recovered,
  state: "SUCCESS",
  missing_inputs: [],
  attempt_no: 28,
  context: {
    ...ctx,
    historical_state: null,
    issue_history: { ...ctx.issue_history, retry_succeeded: true },
  },
} satisfies Task;
const api = "*/api/v1/tasks";
function setup(task: Task, list = false) {
  const user = userEvent.setup();
  server.use(
    http.get(api, () => HttpResponse.json({ items: [task], total_count: 1, next_cursor: null })),
    http.get(api + "/:id", ({ params }) =>
      HttpResponse.json(params.id === next ? { ...retried, id: next } : task),
    ),
    http.get(api + "/:id/attempts", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
    http.get(api + "/:id/trace", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", list ? "/tasks" : "/tasks/" + task.id);
  render(<App />);
  return user;
}

it("列表和详情以已恢复为主，原失败只留历史，后继与原场次对应", async () => {
  const user = setup(recovered, true);
  const list = within(await screen.findByTestId("tasks-page"));
  const row = await list.findByRole("link", { name: /异常记录合成场次/ });
  expect(row).toHaveTextContent("历史失败已恢复");
  expect(row).not.toHaveTextContent(/旧分片|校对未取得可用结果/);
  await user.click(row);
  const status = within(await screen.findByRole("region", { name: "任务状态" }));
  expect(status.queryByText(/校对未取得可用结果|自动重试/)).toBeNull();
  expect(status.getByRole("link", { name: /查看后继任务/ })).toHaveAttribute(
    "href",
    "/tasks/" + next,
  );
  const button = screen.getByRole("button", { name: "查看异常记录" });
  await user.click(button);
  const history = within(await screen.findByRole("region", { name: "异常与恢复历史" }));
  expect(history.getByText(/原任务记录 · 校对未取得可用结果/)).toBeVisible();
  expect(history.getByText(/原任务缺失输入 · 旧分片/)).toBeVisible();
  expect(history.getByText(/模型输出结构不符合约定/)).toBeVisible();
  expect(history.getByText("26 次")).toBeVisible();
  expect(history.getByText(/首次 · 第 1 次尝试 · 2026\/12\/10 09:00:00/)).toBeVisible();
  expect(history.getByText(/末次 · 第 27 次尝试 · 2026\/12\/10 10:00:00/)).toBeVisible();
  expect(history.getByText(/时间未留存/)).toBeVisible();
  expect(history.getByText("错误码未留存")).toBeVisible();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(button).toHaveFocus());
  await user.click(status.getByRole("link", { name: /查看后继任务/ }));
  const back = await screen.findByRole("link", { name: "返回原任务" });
  expect(back).toHaveAttribute("href", "/tasks/" + recovered.id);
  expect(screen.queryByRole("link", { name: "返回直播" })).toBeNull();
  await user.click(back);
  expect(await screen.findByRole("button", { name: "查看异常记录" })).toBeVisible();
  expect(window.location.pathname).toBe("/tasks/" + recovered.id);
});

it("只给同场且目标匹配的后继任务恢复来源入口", () => {
  const state = { recoveryOrigin: { ...successorFor(recovered), fromLive: true } };
  const target = { ...retried, id: next };
  expect(recoveryReturn(state, target)).toBe(
    "/tasks/" + recovered.id + "?from=live&live_session_id=" + session,
  );
  expect(recoveryReturn(state, recovered)).toBeNull();
  expect(
    recoveryReturn(state, { ...target, context: { ...ctx, live_session_id: next } }),
  ).toBeNull();
  expect(
    recoveryReturn({ recoveryOrigin: { ...state.recoveryOrigin, source: "../settings" } }, target),
  ).toBeNull();
});
it("同一任务重试后交付不再显示失败横幅，无后继入口", async () => {
  setup(retried);
  expect(await screen.findByText("重试后已交付")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("link", { name: /查看后继任务/ })).toBeNull();
  expect(taskStatusInfo({ ...retried, context: null }).retryDelivered).toBe(false);
});
it("缺少可见后继不伪造链接，费用待核、归档和换版独立", () => {
  for (const id of [recovered.id, "../settings", ""])
    expect(successorFor({ ...recovered, context: { ...ctx, recovery_task_id: id } })).toBeNull();
  const pending = {
    ...ctx,
    bills: [
      {
        currency: "CNY",
        amount: null,
        unknown: true,
        estimated: false,
        pending: false,
        tokens: null,
        audio_seconds: null,
      },
    ],
  };
  expect(successorFor({ ...recovered, context: pending })).toBeNull();
  expect(
    taskStatusInfo({ ...retried, context: { ...pending, historical_state: null } }).retryDelivered,
  ).toBe(false);
  expect(
    taskDisplayState({
      ...recovered,
      context: { ...ctx, historical_state: null, archived: true, exception_status: "REPROCESS" },
    }),
  ).toBe("ARCHIVED");
  const replaced = {
    ...recovered,
    state: "CANCELLED",
    reason: "input_superseded",
    context: { ...ctx, historical_state: null, replacement_task_id: next },
  } satisfies Task;
  expect(taskStatusInfo(replaced).display).toBe("REPLACED");
  expect(successorFor(replaced)?.id).toBe(next);
  expect(successorFor({ ...replaced, reason: "cancel_requested" })).toBeNull();
});
