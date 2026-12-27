import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import type { Task } from "../api/tasks";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { taskGuidance } from "./taskGuidance";
import { useLayoutStore } from "../stores/layoutStore";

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

it("评测任务从普通列表进入不补造来源，从评测历史进入可返回原模板、版本及记录", async () => {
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
  expect(screen.getByText("尚缺：逐字稿校对")).toBeVisible();
  await user.click(within(review).getByRole("link"));
  const back = await screen.findByRole("link", { name: "返回评测历史" });
  expect(back).toHaveAttribute(
    "href",
    `/prompts/${templateId}?view=history&reviewTemplate=${templateId}&reviewVersion=${versionId}&reviewTask=${task.id}`,
  );
  await user.click(back);
  await waitFor(() =>
    expect(document.getElementById(`review-${task.id}`)).toHaveAttribute("aria-current", "true"),
  );
  expect(screen.getByRole("button", { name: "评测历史" })).toHaveAttribute("aria-pressed", "true");
  expect(document.getElementById(`review-${task.id}`)?.querySelector("a")).toHaveFocus();
  window.history.back();
  expect(await screen.findByRole("link", { name: "返回评测历史" })).toBeVisible();
  window.history.forward();
  await waitFor(() => expect(document.getElementById(`review-${task.id}`)).toBeVisible());
  await user.click(screen.getByRole("tab", { name: /任务详情/ }));
  await user.click(await screen.findByRole("link", { name: "返回评测历史" }));
  expect(await screen.findByRole("button", { name: "评测历史" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await user.click(screen.getByRole("button", { name: "提示词正文" }));
  expect(screen.getByRole("button", { name: "提示词正文" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

it.each(["SUCCESS", "PARTIAL_SUCCESS"] as const)("评测交付状态 %s", async (state) => {
  const user = userEvent.setup();
  const task = {
    ...taskFixture,
    id: "00000000-0000-4000-8000-000000000731",
    kind: "prompt.test.topics",
    state,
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
  if (state === "SUCCESS") {
    expect(outputs.getByText("A/B 评测通过")).toBeVisible();
    expect(outputs.getByText("基线 A 与候选 B 均通过结构与语义校验。")).toBeVisible();
  } else {
    expect(screen.getByText("待核验")).toBeVisible();
    expect(outputs.queryByText("A/B 评测通过")).toBeNull();
    expect(outputs.getByText("A/B 评测需要复核")).toBeVisible();
    expect(outputs.getByText("评测结果仍需核验，请核对任务状态及费用。")).toBeVisible();
  }
  expect(outputs.getByText("真实模型 · 3 个历史样本")).toBeVisible();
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

it.each([
  ["SUCCESS", "已完成"],
  ["PARTIAL_SUCCESS", "待核验"],
] as const)("评测未通过时单列校验结论并保留任务交付状态 %s", async (state, label) => {
  const task = {
    ...taskFixture,
    id: "00000000-0000-4000-8000-000000000751",
    kind: "prompt.test.rebuild",
    state,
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
  expect(screen.getByText(label)).toBeVisible();
  expect(outputs.getByText("A/B 评测未通过")).toBeVisible();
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

const reviewTaskId = "00000000-0000-4000-8000-000000000781";
const reviewTemplate = "00000000-0000-4000-8000-000000000782";
const reviewVersion = "00000000-0000-4000-8000-000000000783";
const anchor = `reviewTemplate=${reviewTemplate}&reviewVersion=${reviewVersion}&reviewTask=${reviewTaskId}`;
const source = `/tasks/${reviewTaskId}?from=review-directory&${anchor}`;

it.each(["其他模板", "记录移除", "无权限"])(
  "评测来源失效时保留任务但不跳转 · %s",
  async (reason) => {
    serve({
      ...taskFixture,
      id: reviewTaskId,
      kind: "prompt.test.correction",
      result_resource_url: null,
    });
    server.use(
      http.get(`*/api/v1/prompts/${reviewTemplate}/tests`, () =>
        reason === "无权限"
          ? new HttpResponse(null, { status: 403 })
          : HttpResponse.json({ items: reason === "记录移除" ? [] : [{ id: reviewTaskId }] }),
      ),
      http.get(`*/api/v1/prompt-versions/${reviewVersion}`, () =>
        HttpResponse.json({
          id: reviewVersion,
          template_id: reason === "其他模板" ? sessionId : reviewTemplate,
        }),
      ),
    );
    window.history.replaceState({}, "", source);
    render(<App />);
    expect(await screen.findByText("原评测记录或版本暂不可用，已保留任务详情。")).toBeVisible();
    expect(screen.queryByRole("link", { name: "返回评测历史" })).toBeNull();
  },
);

it.each([
  "/tasks/" + reviewTaskId,
  source + "&from=live",
  source + "&return=https://invalid.example",
  source.replace("reviewTask=" + reviewTaskId, "reviewTask=" + sessionId),
  source.replace(reviewTemplate, sessionId),
  source.replace(reviewVersion, "../wrong"),
])("直达及非明确来源不读取评测清单、不显示返回 · %s", async (url) => {
  let reads = 0;
  serve({
    ...taskFixture,
    id: reviewTaskId,
    kind: "prompt.test.correction",
    result_resource_url: "/prompts/" + reviewTemplate,
  });
  server.use(
    http.get("*/api/v1/prompts/:id/tests", () => {
      reads++;
      return HttpResponse.json({ items: [] });
    }),
  );
  window.history.replaceState({}, "", url);
  render(<App />);
  await screen.findByTestId("task-detail-page");
  expect(screen.queryByRole("link", { name: "返回评测历史" })).toBeNull();
  expect(reads).toBe(0);
});

function serveDirectoryReview() {
  const publishedId = "00000000-0000-4000-8000-000000000784";
  const template = {
    id: reviewTemplate,
    key: "PT-025",
    name: "逐字稿校对",
    integration: "pilot",
    revision: 3,
    published_version_id: publishedId,
  };
  const previous = {
    id: reviewVersion,
    template_id: reviewTemplate,
    revision: 2,
    state: "retired",
    body: "历史规则",
    model_role: "fast",
    schema_ref: "",
    output_schema: {},
    required_payload_keys: [],
    allowed_modes: [],
    created_at: "2026-12-10T00:00:00Z",
    change_reason: null,
    etag: "old",
  };
  const current = {
    ...previous,
    id: publishedId,
    revision: 3,
    state: "published",
    body: "当前规则",
  };
  const row = {
    id: reviewTaskId,
    state: "SUCCESS",
    task_code: "PT-025",
    mode: "replay",
    candidate_version_id: publishedId,
    baseline_version_id: reviewVersion,
    created_at: previous.created_at,
    result: null,
  };
  serve({
    ...taskFixture,
    id: reviewTaskId,
    kind: "prompt.test.correction",
    result_resource_url: null,
  });
  server.use(
    http.get("*/api/v1/prompts", () => HttpResponse.json({ items: [template], next_cursor: null })),
    http.get(`*/api/v1/prompts/${reviewTemplate}/versions`, () =>
      HttpResponse.json({ items: [current, previous], next_cursor: null }),
    ),
    http.get("*/api/v1/prompt-versions/:id", ({ params }) =>
      HttpResponse.json(params.id === reviewVersion ? previous : current),
    ),
    http.get(`*/api/v1/prompts/${reviewTemplate}/tests`, () => HttpResponse.json({ items: [row] })),
  );
  return { previous, current };
}

it("从目录页返回原选历史版本，不另建模板标签，已移除的评测不误选其余记录", async () => {
  const user = userEvent.setup();
  const { previous } = serveDirectoryReview();
  useLayoutStore.getState().setTabValue("/prompts", "prompt-editor-view", JSON.stringify("editor"));
  window.history.replaceState({}, "", source);
  const page = render(<App />);
  await user.click(await screen.findByRole("link", { name: "返回评测历史" }));
  await waitFor(() =>
    expect(document.getElementById("review-" + reviewTaskId)).toHaveAttribute(
      "aria-current",
      "true",
    ),
  );
  expect(window.location.pathname).toBe("/prompts");
  expect(screen.getByRole("button", { name: /打开版本历史，当前为历史版本 V2/ })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "提示词正文" }));
  expect(await screen.findByLabelText("模板正文")).toHaveValue(previous.body);
  page.unmount();
  window.history.replaceState(
    {},
    "",
    `/prompts?view=history&${anchor.replace(reviewTaskId, sessionId)}`,
  );
  render(<App />);
  expect(await screen.findByText(/原评测记录已不可用/)).toBeVisible();
  expect(document.getElementById("review-" + reviewTaskId)).not.toHaveAttribute("aria-current");
});

it("返回评测后连续用方向键切换页签，清理定位参数时焦点保留在原编辑器", async () => {
  const user = userEvent.setup();
  const { previous } = serveDirectoryReview();
  window.history.replaceState({}, "", source);
  render(<App />);
  await user.click(await screen.findByRole("link", { name: "返回评测历史" }));
  await waitFor(() =>
    expect(document.getElementById("review-" + reviewTaskId)?.querySelector("a")).toHaveFocus(),
  );
  const tabs = within(screen.getByRole("group", { name: "编辑区域" }));
  tabs.getByRole("button", { name: "评测历史" }).focus();
  await user.keyboard("{ArrowLeft}");
  expect(window.location.search).toBe("");
  expect(tabs.getByRole("button", { name: "编译预览", pressed: true })).toHaveFocus();
  await user.keyboard("{ArrowLeft}{ArrowLeft}");
  expect(tabs.getByRole("button", { name: "提示词正文", pressed: true })).toHaveFocus();
  expect(screen.getByLabelText("模板正文")).toHaveValue(previous.body);
});

it.each(["放弃修改", "保存草稿"])(
  "从当前版本返回同模板的历史评测，继续编辑不丢修改，%s 后定位到正确版本",
  async (action) => {
    const user = userEvent.setup();
    const { current, previous } = serveDirectoryReview();
    window.history.replaceState({}, "", source);
    render(<App />);
    await screen.findByRole("link", { name: "返回评测历史" });
    await user.click(screen.getByRole("button", { name: "提示词工程" }));
    const editor = await screen.findByRole("textbox", { name: "模板正文" });
    expect(editor).toHaveValue(current.body);
    await user.type(editor, "待确认");
    await user.click(screen.getByRole("tab", { name: /任务详情/ }));
    await user.click(await screen.findByRole("link", { name: "返回评测历史" }));
    expect(await screen.findByText(/已保留未保存的修改/)).toBeVisible();
    expect(await screen.findByRole("textbox", { name: "模板正文" })).toHaveValue(
      current.body + "待确认",
    );
    await user.click(screen.getByRole("button", { name: "放弃修改" }));
    await user.click(screen.getByRole("button", { name: "继续编辑" }));
    expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue(current.body + "待确认");
    if (action === "保存草稿") {
      const draft = {
        ...current,
        id: "00000000-0000-4000-8000-000000000785",
        revision: 4,
        state: "draft",
        body: current.body + "待确认",
      };
      server.use(
        http.post(`*/api/v1/prompts/${reviewTemplate}/versions`, async ({ request }) => {
          expect(await request.json()).toMatchObject({
            body: draft.body,
            base_version_id: current.id,
          });
          return HttpResponse.json(draft);
        }),
        http.get(`*/api/v1/prompts/${reviewTemplate}/versions`, () =>
          HttpResponse.json({ items: [draft, current, previous], next_cursor: null }),
        ),
        http.get(`*/api/v1/prompt-versions/${draft.id}`, () => HttpResponse.json(draft)),
      );
      await user.click(screen.getByRole("button", { name: "保存草稿" }));
      expect(await screen.findByText(/草稿 V4 已保存/)).toBeVisible();
      expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue(draft.body);
      expect(window.location.search).toBe("");
      return;
    }
    await user.click(screen.getByRole("button", { name: "放弃修改" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "放弃修改" }));
    await waitFor(() =>
      expect(document.getElementById("review-" + reviewTaskId)?.querySelector("a")).toHaveFocus(),
    );
    expect(screen.getByRole("button", { name: /当前为历史版本 V2/ })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "提示词正文" }));
    expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue(previous.body);
  },
);

it("同模板同评测在基准和候选版本间前进后退时，焦点与正文跟随目标版本", async () => {
  const user = userEvent.setup();
  const { current, previous } = serveDirectoryReview();
  const target = `/prompts/${reviewTemplate}?view=history&${anchor}`;
  window.history.replaceState({}, "", target);
  window.history.pushState({}, "", target.replace(previous.id, current.id));
  render(<App />);
  const expectVersion = async (version: string) => {
    await waitFor(() => {
      expect(screen.getByRole("button", { name: `打开版本历史，当前为${version}` })).toBeVisible();
      expect(document.getElementById("review-" + reviewTaskId)?.querySelector("a")).toHaveFocus();
    });
  };
  await expectVersion("已发布 V3");
  window.history.back();
  await expectVersion("历史版本 V2");
  window.history.forward();
  await expectVersion("已发布 V3");
  await user.click(screen.getByRole("button", { name: "提示词正文" }));
  expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue(current.body);
});
