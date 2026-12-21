import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import type { ApiSchemas } from "../api/client";
import type { PromptTemplate, PromptVersion } from "../api/prompts";
import { server } from "../test/server";

it("优先显示已接入场景，保存独立草稿、对比和编译预览，保护未保存修改", async () => {
  const user = userEvent.setup();
  const template: PromptTemplate = {
    id: "00000000-0000-4000-8000-000000000025",
    key: "PT-025",
    name: "实时财经逐字稿候选校对",
    integration: "pilot",
    revision: 1,
    published_version_id: "00000000-0000-4000-8000-000000000125",
  };
  const baseline: PromptVersion = {
    id: "00000000-0000-4000-8000-000000000125",
    template_id: template.id,
    revision: 1,
    state: "published",
    body: "原始校对指令",
    model_role: "fast",
    schema_ref: "schemas/ai/transcript-term-proposals.schema.json",
    output_schema: { type: "object" },
    required_payload_keys: ["segments", "context"],
    allowed_modes: ["pipeline"],
    created_at: "2026-12-20T00:00:00Z",
    change_reason: null,
    etag: "fixture-published",
  };
  const planned: PromptTemplate = {
    ...template,
    id: "00000000-0000-4000-8000-000000000022",
    key: "PT-022",
    name: "深度研究",
    integration: "planned",
    published_version_id: "00000000-0000-4000-8000-000000000122",
  };
  let draft: PromptVersion | null = null;
  let saves = 0;
  server.use(
    http.get("*/api/v1/prompts", () =>
      HttpResponse.json({
        items: [
          planned,
          ...Array.from({ length: 10 }, (_, i) => ({
            ...planned,
            id: planned.id.slice(0, -2) + String(30 + i),
            key: "PT-0" + String(30 + i),
            name: "规划任务" + String(i),
          })),
          { ...template, revision: draft?.revision ?? 1 },
        ],
        next_cursor: null,
      }),
    ),
    http.get("*/api/v1/prompts/:id/versions", () =>
      HttpResponse.json({
        items: draft ? [draft, baseline] : [baseline],
        next_cursor: null,
      }),
    ),
    http.get("*/api/v1/prompt-versions/:id", ({ params }) =>
      HttpResponse.json(params.id === draft?.id ? draft : baseline),
    ),
    http.post("*/api/v1/prompts/:id/versions", async ({ request }) => {
      saves += 1;
      const body = (await request.json()) as ApiSchemas["PromptWrite"];
      expect(body.base_version_id).toBe(baseline.id);
      expect(body.change_reason).toBe("加强术语");
      expect(request.headers.get("Idempotency-Key")).toBeTruthy();
      expect(request.headers.get("X-CSRF-Token")).toBeTruthy();
      draft = {
        ...baseline,
        id: "00000000-0000-4000-8000-000000000225",
        revision: 2,
        state: "draft",
        body: body.body,
        change_reason: body.change_reason,
        etag: "fixture-draft",
      };
      return HttpResponse.json(draft);
    }),
    http.post("*/api/v1/prompts/:id/preview", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["PromptPreviewWrite"];
      expect(body.version_id).toBe(draft?.id);
      expect(body.payload).toHaveProperty("segments");
      return HttpResponse.json({
        system_message: "编译后的校对规则",
        data_message: "独立样本",
        schema_hash: "test",
      });
    }),
  );
  window.history.replaceState({}, "", "/prompts");
  render(<App />);
  const editor = await screen.findByRole("textbox", { name: "模板正文" }, { timeout: 5000 });
  expect(editor).toHaveValue(baseline.body);
  expect(screen.queryByText(/草稿通过历史样本评测/)).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "使用帮助" }));
  expect(await screen.findByText(/草稿通过历史样本评测/)).toBeVisible();
  await user.keyboard("{Escape}");
  expect(
    screen.queryByText("schemas/ai/transcript-term-proposals.schema.json"),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "查看输出结构" }));
  expect(await screen.findByText("schemas/ai/transcript-term-proposals.schema.json")).toBeVisible();
  await user.keyboard("{Escape}");
  const directory = within(screen.getByRole("complementary", { name: "模板目录" }));
  const search = screen.getByRole("textbox", { name: "搜索提示词" });
  expect(directory.getByRole("button", { name: /受控试用.*1/ })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(directory.getByRole("button", { name: /规划模板.*11/ })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(directory.queryByText(planned.name)).not.toBeInTheDocument();
  await user.type(search, "pt-039");
  expect(directory.getByText("规划任务9")).toBeVisible();
  await user.clear(search);
  expect(directory.queryByText("规划任务9")).not.toBeInTheDocument();
  await user.type(search, "pt-025");
  expect(directory.getByRole("button", { name: template.name })).toHaveAttribute(
    "title",
    "实时财经逐字稿候选校对（PT-025）",
  );
  expect(directory.queryByText(/PT-/)).not.toBeInTheDocument();
  expect(directory.queryByRole("button", { name: planned.name })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: template.name })).toHaveAttribute(
    "title",
    template.key,
  );
  await user.clear(search);
  await user.click(directory.getByRole("button", { name: /规划模板/ }));
  expect(directory.queryByRole("button", { name: "下一页" })).not.toBeInTheDocument();
  expect(directory.getByText(planned.name)).toBeVisible();
  expect(directory.getByText("规划任务9")).toBeVisible();
  await user.clear(editor);
  await user.type(editor, baseline.body);
  expect(screen.queryByText("未保存修改")).not.toBeInTheDocument();
  await user.clear(editor);
  await user.type(editor, "新的校对指令");
  await user.keyboard("{Control>}s{/Control}");
  expect(screen.getByRole("textbox", { name: "修改说明" })).toHaveFocus();
  expect(saves).toBe(0);
  await user.click(directory.getByRole("button", { name: /受控试用/ }));
  expect(directory.queryByRole("button", { name: template.name })).not.toBeInTheDocument();
  await user.type(search, "025");
  expect(directory.getByText(template.name)).toBeVisible();
  await user.type(search, "不存在");
  await user.click(screen.getByRole("button", { name: "清空搜索条件" }));
  expect(directory.queryByText(template.name)).not.toBeInTheDocument();
  expect(search).toHaveValue("");
  await user.click(screen.getByRole("button", { name: "专注模式" }));
  expect(screen.queryByRole("complementary", { name: "模板目录" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "退出专注" }));
  expect(editor).toHaveValue("新的校对指令");
  await user.click(screen.getByRole("button", { name: "版本对比" }));
  expect(screen.getByText("未保存草稿")).toBeVisible();
  expect(screen.queryByRole("combobox", { name: "当前对比版本" })).not.toBeInTheDocument();
  expect(screen.getByText("基于 V1 编辑")).toBeVisible();
  expect(screen.getByText("新的").tagName).toBe("INS");
  await user.click(screen.getByRole("button", { name: "提示词正文" }));
  await user.type(screen.getByRole("textbox", { name: "修改说明" }), "加强术语");
  await user.click(screen.getByRole("button", { name: planned.name }));
  const dialog = await screen.findByRole("dialog");
  await user.click(within(dialog).getByRole("button", { name: "继续编辑" }));
  expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue("新的校对指令");
  await user.click(screen.getByRole("button", { name: "编译预览" }));
  const sample = screen.getByRole("textbox", { name: "样本 JSON" });
  await user.clear(sample);
  await user.paste('{"segments":["校对内容"]}');
  expect(screen.getByText("缺少必填变量：context")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "补齐缺失字段" }));
  expect(screen.getByRole("button", { name: "编译检查" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "保存草稿" }));
  await waitFor(() => expect(saves).toBe(1));
  await waitFor(() => expect(screen.queryByText("未保存修改")).not.toBeInTheDocument());
  await user.click(screen.getByRole("button", { name: "版本对比" }));
  expect((await screen.findByText("原始")).tagName).toBe("DEL");
  expect(screen.getByText("新的").tagName).toBe("INS");
  await user.selectOptions(
    screen.getByLabelText("对比基准"),
    "00000000-0000-4000-8000-000000000225",
  );
  expect(await screen.findByText(/两个版本的正文相同/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "与发布版对比" }));
  expect(await screen.findByText("基准 V1")).toBeVisible();
  expect(screen.getByText("当前 V2")).toBeVisible();
  expect(screen.getByRole("combobox", { name: "当前对比版本" })).toHaveValue(
    "00000000-0000-4000-8000-000000000225",
  );
  await user.click(screen.getByRole("button", { name: "编译预览" }));
  const savedSample = screen.getByRole("textbox", { name: "样本 JSON" });
  expect(savedSample).toHaveValue('{"segments":["校对内容"],\n  "context": null\n}');
  await user.click(screen.getByRole("button", { name: "编译检查" }));
  expect(await screen.findByText("编译后的校对规则")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "提示词正文" }));
  await user.type(screen.getByRole("textbox", { name: "模板正文" }), "未保存");
  await user.click(screen.getByRole("button", { name: "编译预览" }));
  expect(screen.queryByText("编译后的校对规则")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "提示词正文" }));
  await user.click(screen.getByRole("button", { name: "关闭 提示词工程" }));
  expect(await screen.findByText("关闭包含未保存提示词的标签？")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "取消关闭" }));
  expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue("新的校对指令未保存");
});

it("独立 A/B 评测通过后可人工发布，并从历史版本回滚", async () => {
  const user = userEvent.setup();
  const template: PromptTemplate = {
    id: "00000000-0000-4000-8000-000000000020",
    key: "PT-020",
    name: "知识库问答",
    integration: "offline",
    revision: 2,
    published_version_id: "00000000-0000-4000-8000-000000000120",
  };
  let baseline: PromptVersion = {
    id: template.published_version_id ?? "",
    template_id: template.id,
    revision: 1,
    state: "published",
    body: "原问答规则",
    model_role: "fast",
    schema_ref: "schemas/ai/answer.schema.json",
    output_schema: { type: "object" },
    required_payload_keys: ["question", "retrieval_results"],
    allowed_modes: ["knowledge"],
    created_at: "2026-12-21T00:00:00Z",
    change_reason: null,
    etag: "baseline-etag",
  };
  let draft: PromptVersion = {
    ...baseline,
    id: "00000000-0000-4000-8000-000000000220",
    revision: 2,
    state: "draft",
    body: "新问答规则",
    etag: "candidate-etag",
  };
  let restored: PromptVersion | null = null;
  let review: ApiSchemas["PromptReview"] | null = null;
  let published = false;
  let sampleRequests = 0;
  server.use(
    http.get("*/api/v1/prompts", () =>
      HttpResponse.json({
        items: [
          {
            ...template,
            revision: restored ? 3 : 2,
            published_version_id: restored?.id ?? (published ? draft.id : baseline.id),
          },
        ],
        next_cursor: null,
      }),
    ),
    http.get("*/api/v1/prompts/:id/versions", () =>
      HttpResponse.json({
        items: [...(restored ? [restored] : []), draft, baseline],
        next_cursor: null,
      }),
    ),
    http.get("*/api/v1/prompt-versions/:id", ({ params }) =>
      HttpResponse.json(
        params.id === draft.id ? draft : params.id === restored?.id ? restored : baseline,
      ),
    ),
    http.get("*/api/v1/prompts/:id/samples", () => {
      sampleRequests++;
      return HttpResponse.json({ items: [] });
    }),
    http.get("*/api/v1/prompts/:id/tests", () =>
      HttpResponse.json({
        items: review
          ? [review, { ...review, id: "old-test", baseline_version_id: "old-baseline" }]
          : [],
      }),
    ),
    http.post("*/api/v1/prompts/:id/test", async ({ request }) => {
      const data = (await request.json()) as ApiSchemas["PromptTest"];
      expect(data.mode).toBe("replay");
      expect(data.candidate_version_id).toBe(draft.id);
      const side: ApiSchemas["PromptReviewSide"] = {
        valid: true,
        output: { sections: [] },
        reason: null,
        elapsed_ms: 1,
        model: "示例模型",
        agent_run_id: null,
        input_tokens: null,
        output_tokens: null,
        cost_cny: null,
        cost_unknown: false,
      };
      review = {
        id: "00000000-0000-4000-8000-000000000320",
        state: "SUCCESS",
        candidate_version_id: draft.id,
        baseline_version_id: baseline.id,
        task_code: "PT-020",
        created_at: baseline.created_at,
        mode: "replay",
        reason: null,
        result: {
          mode: "replay",
          task_code: "PT-020",
          baseline: side,
          candidate: side,
          sample_version_ids: ["00000000-0000-4000-8000-000000000420"],
          safe_to_review: true,
        },
      };
      return HttpResponse.json(
        {
          task_id: review.id,
          state: "QUEUED",
          status_url: "/tasks/test",
          resource_id: null,
          resource_url: null,
        },
        { status: 202 },
      );
    }),
    http.post("*/api/v1/prompt-versions/:id/publish", async ({ request }) => {
      expect(request.headers.get("If-Match")).toBe("candidate-etag");
      const body = (await request.json()) as ApiSchemas["PromptReleaseWrite"];
      expect(body.test_task_ids).toEqual([review?.id]);
      published = true;
      baseline = { ...baseline, state: "retired", etag: "retired-etag" };
      draft = { ...draft, state: "published", etag: "published-etag" };
      return HttpResponse.json({ ok: true });
    }),
    http.post("*/api/v1/prompt-versions/:id/rollback", ({ request }) => {
      expect(request.headers.get("If-Match")).toBe("retired-etag");
      restored = {
        ...baseline,
        id: "00000000-0000-4000-8000-000000000520",
        state: "published",
        revision: 3,
        etag: "restored-etag",
      };
      draft = { ...draft, state: "retired" };
      return HttpResponse.json({ ok: true });
    }),
  );
  window.history.replaceState({}, "", "/prompts");
  render(<App />);
  await screen.findByRole("textbox", { name: "模板正文" }, { timeout: 5000 });
  const timeline = within(screen.getByRole("list", { name: "版本历史" }));
  expect(timeline.getByRole("button", { name: /已发布 V1/ })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await user.click(screen.getByRole("button", { name: "评测与发布" }));
  expect(await screen.findByText("暂无评测记录")).toBeVisible();
  expect(screen.queryByRole("button", { name: "新建评测" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "切换到草稿 V2" }));
  expect(await screen.findByText(/发布前需通过离线回放校验/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "确认发布" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("历史输入版本 ID")).not.toBeInTheDocument();
  expect(sampleRequests).toBe(0);
  await user.click(screen.getByRole("button", { name: "新建评测" }));
  expect(await screen.findByRole("dialog", { name: "新建 A/B 评测" })).toBeVisible();
  expect(screen.queryByLabelText("本次费用上限")).not.toBeInTheDocument();
  await user.type(
    screen.getByRole("textbox", { name: "历史输入版本 ID" }),
    "00000000-0000-4000-8000-000000000420",
  );
  await user.type(screen.getByRole("textbox", { name: "模型与参数说明" }), "示例模型");
  // Paste JSON because braces are interpreted as keyboard commands by userEvent.type.
  await user.click(screen.getByRole("textbox", { name: "A 基线输出 JSON" }));
  await user.paste('{"sections":[]}');
  await user.click(screen.getByRole("textbox", { name: "B 候选输出 JSON" }));
  await user.paste('{"sections":[]}');
  await user.click(screen.getByRole("button", { name: "开始离线 A/B 校验" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "确认发布" })).toBeEnabled());
  expect(screen.getByText("随发布提交").closest("summary")).toHaveTextContent("知识库问答");
  expect(screen.getByText("随发布提交").closest("details")).toHaveAttribute("open");
  expect(screen.getByText("#old-base → V2").closest("details")).not.toHaveAttribute("open");
  await user.click(screen.getByRole("button", { name: "确认发布" }));
  const dialog = await screen.findByRole("dialog");
  await user.type(within(dialog).getByRole("textbox", { name: "人工确认说明" }), "已核对");
  await user.click(within(dialog).getByRole("button", { name: "发布" }));
  await waitFor(() => expect(published).toBe(true));
  await user.click(await screen.findByRole("button", { name: /历史版本 V1/ }));
  const rollback = await screen.findByRole("button", { name: "回滚至此版本" });
  expect(screen.getByRole("button", { name: "新建评测" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "确认发布" })).not.toBeInTheDocument();
  await user.click(rollback);
  const rollbackDialog = await screen.findByRole("dialog");
  await user.type(
    within(rollbackDialog).getByRole("textbox", { name: "人工确认说明" }),
    "恢复历史",
  );
  await user.click(within(rollbackDialog).getByRole("button", { name: "确认回滚" }));
  await waitFor(() => expect(restored?.revision).toBe(3));
});
