import { render, screen, waitFor, within } from "@testing-library/react";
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

it("真实模型评测把直播标为样本来源，任务详情不再跳回评测历史", async () => {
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
  const view = render(<App />);

  const list = within(await screen.findByTestId("tasks-page", {}, { timeout: 5000 }));
  const row = await list.findByRole("link", { name: /逐字稿校对 A\/B 评测/ });
  expect(row).toHaveTextContent("评测样本：海风说财经 · 盘后复盘与下周市场展望");
  expect(row).toHaveTextContent("已登记评测报告");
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
  expect(within(header).queryByRole("link", { name: "逐字稿校对 A/B 评测" })).toBeNull();
  expect(within(header).queryByRole("link", { name: /评测历史/ })).toBeNull();
  expect(within(header).getByRole("link", { name: "查看样本直播" })).toHaveAttribute(
    "href",
    `/live/${sessionId}`,
  );

  const outputs = within(screen.getByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByText("评测结果")).toBeVisible();
  expect(outputs.queryByRole("link", { name: /评测历史|评测记录/ })).toBeNull();
  expect(outputs.getByText("本次评测未返回可展示的报告。")).toBeVisible();

  const templateId = "00000000-0000-4000-8000-000000000712";
  const versionId = "00000000-0000-4000-8000-000000000713";
  const version = {
    id: versionId,
    template_id: templateId,
    revision: 2,
    state: "draft",
    body: "校对规则",
    model_role: "fast",
    schema_ref: "schemas/ai/correction.schema.json",
    output_schema: { type: "object" },
    required_payload_keys: ["segments"],
    allowed_modes: ["pipeline"],
    created_at: "2026-12-14T00:00:00Z",
    change_reason: null,
    etag: "review-history",
  };
  server.use(
    http.get("*/api/v1/prompts", () =>
      HttpResponse.json({
        items: [
          {
            id: templateId,
            key: "PT-025",
            name: "逐字稿校对",
            integration: "pilot",
            revision: 2,
            published_version_id: versionId,
          },
        ],
        next_cursor: null,
      }),
    ),
    http.get(`*/api/v1/prompts/${templateId}/versions`, () =>
      HttpResponse.json({ items: [version], next_cursor: null }),
    ),
    http.get(`*/api/v1/prompt-versions/${versionId}`, () => HttpResponse.json(version)),
    http.get(`*/api/v1/prompts/${templateId}/tests`, () =>
      HttpResponse.json({
        items: [
          {
            id: task.id,
            state: "SUCCESS",
            task_code: "PT-025",
            mode: "provider",
            candidate_version_id: versionId,
            baseline_version_id: versionId,
            created_at: "2026-12-14T00:00:00Z",
            reason: null,
            result: null,
          },
        ],
      }),
    ),
  );
  view.unmount();
  window.history.replaceState(
    {},
    "",
    `${task.result_resource_url}?view=history&reviewTask=${task.id}#prompt-review-history`,
  );
  render(<App />);
  await waitFor(() => expect(window.location.pathname).toBe(`/prompts/${templateId}`));
  expect(await screen.findByRole("button", { name: "评测历史" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await waitFor(() => expect(document.getElementById("prompt-review-history")).toBeVisible());
  const review = document.getElementById(`review-${task.id}`);
  if (!review) throw new Error("评测历史应定位到目标任务");
  expect(review).toHaveAttribute("aria-current", "true");
  expect(within(review).getByRole("link")).toHaveAttribute("href", `/tasks/${task.id}`);
  expect(screen.getByText("尚缺：逐字稿校对")).toBeVisible();
});

it("评测成功后在任务详情显示 A/B 结论、双方指标并按需展开输出", async () => {
  const user = userEvent.setup();
  const task = {
    ...taskFixture,
    id: "00000000-0000-4000-8000-000000000731",
    kind: "prompt.test.topics",
    state: "SUCCESS" as const,
    progress: 1,
    attempt_no: 1,
    result_resource_url: "/prompts/00000000-0000-4000-8000-000000000732",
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
      review_detail: {
        mode: "provider" as const,
        task_code: "PT-003",
        sample_version_ids: [
          "00000000-0000-4000-8000-000000000741",
          "00000000-0000-4000-8000-000000000742",
          "00000000-0000-4000-8000-000000000743",
        ],
        baseline: {
          valid: true,
          output: { operations: [{ op: "keep" }] },
          reason: null,
          elapsed_ms: 4382,
          model: "deepseek-flash",
          agent_run_id: "00000000-0000-4000-8000-000000000744",
          input_tokens: 3795,
          output_tokens: 176,
          cost_cny: "0.00899800",
          cost_unknown: false,
        },
        candidate: {
          valid: true,
          output: { operations: [{ op: "add" }] },
          reason: null,
          elapsed_ms: 2279,
          model: "deepseek-flash",
          agent_run_id: "00000000-0000-4000-8000-000000000745",
          input_tokens: 4090,
          output_tokens: 144,
          cost_cny: "0.00933200",
          cost_unknown: false,
        },
        safe_to_review: true,
      },
    },
  };
  serve(task);
  window.history.replaceState({}, "", `/tasks/${task.id}`);
  render(<App />);

  const outputs = within(await screen.findByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByText("A/B 评测通过")).toBeVisible();
  expect(outputs.getByText("真实模型 · 3 个历史样本")).toBeVisible();
  expect(outputs.getByText("基线 A 与候选 B 均通过结构与语义校验。")).toBeVisible();
  const baseline = within(outputs.getByRole("region", { name: "基线 A" }));
  const candidate = within(outputs.getByRole("region", { name: "候选 B" }));
  expect(baseline.getByText("校验通过")).toBeVisible();
  expect(
    baseline.getByText(/4\.38 秒 · 用量 输入 3795 \/ 输出 176 Token · 费用 ¥0\.008998/),
  ).toBeVisible();
  expect(candidate.getByText("校验通过")).toBeVisible();
  expect(
    candidate.getByText(/2\.28 秒 · 用量 输入 4090 \/ 输出 144 Token · 费用 ¥0\.009332/),
  ).toBeVisible();
  expect(outputs.queryByText(/"op": "keep"/)).toBeNull();
  expect(outputs.queryByText(/"op": "add"/)).toBeNull();

  await user.click(outputs.getByRole("button", { name: "查看基线 A 输出" }));
  expect(baseline.getByText(/"op": "keep"/)).toBeVisible();
  expect(outputs.queryByText(/"op": "add"/)).toBeNull();
  expect(outputs.getByRole("button", { name: "收起基线 A 输出" })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await user.click(outputs.getByRole("button", { name: "查看候选 B 输出" }));
  expect(candidate.getByText(/"op": "add"/)).toBeVisible();
});

it("评测未通过时直接说明哪一侧失败及原因", async () => {
  const task = {
    ...taskFixture,
    id: "00000000-0000-4000-8000-000000000751",
    kind: "prompt.test.rebuild",
    state: "PARTIAL_SUCCESS" as const,
    progress: 1,
    attempt_no: 1,
    result_resource_url: "/prompts/00000000-0000-4000-8000-000000000752",
    context: {
      bills: [],
      content_title: null,
      creator_name: null,
      live_session_id: null,
      platform: null,
      scope: null,
      sequence: null,
      playback_start_ms: null,
      result_summary: null,
      result_preview: null,
      result_detail: null,
      simulated: false,
      review_detail: {
        mode: "replay" as const,
        task_code: "PT-004",
        sample_version_ids: [],
        baseline: {
          valid: true,
          output: null,
          reason: null,
          elapsed_ms: 12,
          model: "fixture-model",
          agent_run_id: null,
          input_tokens: null,
          output_tokens: null,
          cost_cny: null,
          cost_unknown: false,
        },
        candidate: {
          valid: false,
          output: null,
          reason: "最终时间轴缺少有序闭合的引用",
          elapsed_ms: 14,
          model: "fixture-model",
          agent_run_id: null,
          input_tokens: null,
          output_tokens: null,
          cost_cny: null,
          cost_unknown: false,
        },
        safe_to_review: false,
      },
    },
  };
  serve(task);
  window.history.replaceState({}, "", `/tasks/${task.id}`);
  render(<App />);

  const outputs = within(await screen.findByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByText("A/B 评测需要复核")).toBeVisible();
  expect(outputs.getByText("候选 B 未通过校验，请核对失败原因或评测记录。")).toBeVisible();
  expect(outputs.getByText("离线回放")).toBeVisible();
  expect(outputs.getByText("最终时间轴缺少有序闭合的引用")).toBeVisible();
  expect(
    within(outputs.getByRole("region", { name: "基线 A" })).queryByText(
      "最终时间轴缺少有序闭合的引用",
    ),
  ).toBeNull();
  expect(outputs.queryByRole("button", { name: /输出/ })).toBeNull();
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
  const outputs = within(screen.getByRole("region", { name: "实际处理结果" }));
  expect(outputs.getByText("本次样本回放未登记可展示的检查报告。")).toBeVisible();
  expect(outputs.queryByRole("link", { name: /评测历史|提示词工程/ })).toBeNull();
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
