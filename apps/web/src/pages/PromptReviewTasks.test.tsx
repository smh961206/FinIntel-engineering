import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import type { Task } from "../api/tasks";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { taskGuidance } from "./taskGuidance";

const sessionId = "00000000-0000-4000-8000-000000000701";
const contentId = "00000000-0000-4000-8000-000000000702";

function serve(task: Task) {
  server.use(
    http.get("*/api/v1/tasks", () => HttpResponse.json({ items: [task], next_cursor: null })),
    http.get("*/api/v1/tasks/:id", () => HttpResponse.json(task)),
    http.get("*/api/v1/tasks/:id/attempts", () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
  );
}

it("真实模型评测把直播标为样本来源，并把主要结果入口留在提示词工程", async () => {
  const user = userEvent.setup();
  const task = {
    ...taskFixture,
    id: "00000000-0000-4000-8000-000000000711",
    kind: "prompt.test.correction",
    content_id: contentId,
    state: "SUCCESS" as const,
    progress: 1,
    attempt_no: 1,
    result_resource_url: "/prompts/00000000-0000-4000-8000-000000000712",
    context: {
      bills: [],
      content_title: "盘后复盘与下周市场展望",
      creator_name: "海风说财经",
      live_session_id: sessionId,
      platform: "douyin" as const,
      scope: null,
      sequence: null,
      playback_start_ms: null,
      result_summary: null,
      result_preview: null,
      result_detail: null,
      simulated: false,
    },
  };
  serve(task);
  window.history.replaceState({}, "", "/tasks");
  render(<App />);

  const list = within(await screen.findByTestId("tasks-page", {}, { timeout: 5000 }));
  const row = await list.findByRole("link", { name: /逐字稿校对 A\/B 评测/ });
  expect(row).toHaveTextContent("评测样本：海风说财经 · 盘后复盘与下周市场展望");
  expect(row).toHaveTextContent("已登记评测结果");
  expect(row).toHaveAttribute("href", `/tasks/${task.id}`);

  await user.click(row);
  const header = screen.getByTestId("task-detail-page").querySelector("header");
  if (!header) throw new Error("任务详情应有页头");
  expect(within(header).getByRole("heading", { level: 1 })).toHaveTextContent(
    "逐字稿校对 A/B 评测",
  );
  expect(within(header).getByText("评测样本：海风说财经 · 盘后复盘与下周市场展望")).toBeVisible();
  expect(within(header).queryByRole("link", { name: "盘后复盘与下周市场展望" })).toBeNull();
  expect(within(header).queryByRole("link", { name: "定位分片" })).toBeNull();
  expect(within(header).getByRole("link", { name: "查看样本直播" })).toHaveAttribute(
    "href",
    `/live/${sessionId}`,
  );

  const outputs = within(screen.getByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByText("评测结果")).toBeVisible();
  expect(outputs.getByRole("link", { name: "查看评测记录" })).toHaveAttribute(
    "href",
    new URL(task.result_resource_url, window.location.origin).href,
  );
});

it("手工提示词回放明确显示未关联直播且不提供直播详情入口", async () => {
  const user = userEvent.setup();
  const task = {
    ...taskFixture,
    id: "00000000-0000-4000-8000-000000000721",
    kind: "prompt.test",
    state: "SUCCESS" as const,
    progress: 1,
    attempt_no: 1,
    result_resource_url: "/prompts/00000000-0000-4000-8000-000000000722",
  };
  serve(task);
  window.history.replaceState({}, "", "/tasks");
  render(<App />);

  const list = within(await screen.findByTestId("tasks-page", {}, { timeout: 5000 }));
  const row = await list.findByRole("link", { name: /提示词样本回放/ });
  expect(row).toHaveTextContent("手工样本 · 未关联直播");
  expect(row).toHaveAttribute("href", `/tasks/${task.id}`);

  await user.click(row);
  const header = screen.getByTestId("task-detail-page").querySelector("header");
  if (!header) throw new Error("任务详情应有页头");
  expect(within(header).getByRole("heading", { level: 1 })).toHaveTextContent("提示词样本回放");
  expect(within(header).getByText("手工样本 · 未关联直播")).toBeVisible();
  expect(header.querySelector('a[href^="/live/"]')).toBeNull();
  expect(within(header).queryByRole("link", { name: "查看样本直播" })).toBeNull();
  expect(
    within(screen.getByRole("region", { name: "实际处理结果" })).getByRole("link", {
      name: "查看评测记录",
    }),
  ).toHaveAttribute("href", new URL(task.result_resource_url, window.location.origin).href);
});

it("评测失败的通用处理建议进入提示词工程，即使样本来源直播可见", () => {
  const guidance = taskGuidance({
    ...taskFixture,
    kind: "prompt.test.summary",
    content_id: contentId,
    state: "FAILED",
    reason: "UNRECORDED_REVIEW_ERROR",
    context: {
      bills: [],
      content_title: "盘后复盘与下周市场展望",
      creator_name: "海风说财经",
      live_session_id: sessionId,
      platform: "douyin",
      scope: null,
      sequence: null,
      playback_start_ms: null,
      result_summary: null,
      result_preview: null,
      result_detail: null,
      simulated: false,
    },
  });
  expect(guidance).toEqual({
    advice: "请查看执行记录，核对任务编号和错误码。",
    destination: "提示词工程",
  });
});
