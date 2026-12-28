import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import type { ApiSchemas } from "../api/client";
import type { PromptTemplate, PromptVersion } from "../api/prompts";
import { useLayoutStore } from "../stores/layoutStore";
import { server } from "../test/server";

it("仅显示业务模板，保存独立草稿、对比和编译预览，保护未保存修改", async () => {
  const user = userEvent.setup();
  const template: PromptTemplate = {
    id: "00000000-0000-4000-8000-000000000025",
    key: "PT-025",
    name: "逐字稿校对",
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
          { ...template, id: "shared", key: "global", name: "全局规则", integration: "shared" },
          { ...template, id: "qa", key: "PT-020", name: "知识库问答", integration: "offline" },
          {
            ...template,
            id: "delta",
            key: "PT-003",
            name: "实时主题时间轴",
            integration: "offline",
          },
          {
            ...template,
            id: "final",
            key: "PT-004",
            name: "最终时间轴",
            integration: "offline",
          },
          { ...template, revision: draft?.revision ?? 1 },
          { ...template, id: "layout", key: "PT-026", name: "语义分段" },
        ],
        next_cursor: null,
      }),
    ),
    http.get("*/api/v1/prompts/:id/tests", () => HttpResponse.json({ items: [] })),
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
      expect(body.change_reason).toBe("更新提示词正文");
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
  expect(screen.queryByText(/受控试用/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "评测与发布" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "执行日志" })).not.toBeInTheDocument();
  expect(screen.queryByText(/草稿通过历史样本评测/)).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "使用帮助" }));
  expect(await screen.findByText(/草稿通过历史样本评测/)).toBeVisible();
  await user.keyboard("{Escape}");
  expect(
    screen.queryByText("schemas/ai/transcript-term-proposals.schema.json"),
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("list", { name: "版本历史" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "模型与变量" }));
  const modelSheet = await screen.findByRole("dialog", { name: "模型与变量" });
  expect(modelSheet).toHaveTextContent("segments");
  expect(modelSheet.querySelector("details")).toBeNull();
  expect(screen.queryByRole("button", { name: "查看输出结构" })).not.toBeInTheDocument();
  expect(screen.getByText("schemas/ai/transcript-term-proposals.schema.json")).toBeVisible();
  await user.keyboard("{Escape}");
  const directory = within(screen.getByRole("complementary", { name: "模板目录" }));
  const search = screen.getByRole("textbox", { name: "搜索提示词" });
  expect(directory.getByRole("button", { name: /业务模板.*2/ })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(directory.queryByText(/规划模板|公共规则|知识库问答/)).not.toBeInTheDocument();
  expect(directory.getByText("实时主题时间轴")).toBeVisible();
  expect(directory.getByText("语义分段")).toBeVisible();
  await user.click(directory.getByRole("button", { name: /离线接入.*1/ }));
  await user.type(search, "pt-020");
  expect(directory.getByText("未找到匹配模板")).toBeVisible();
  await user.clear(search);
  await user.type(search, "pt-004");
  expect(directory.getByText("未找到匹配模板")).toBeVisible();
  await user.clear(search);
  await user.type(search, "pt-025");
  expect(directory.getByRole("button", { name: template.name })).toHaveAttribute(
    "title",
    "逐字稿校对（PT-025）",
  );
  expect(directory.queryByText(/PT-/)).not.toBeInTheDocument();
  expect(directory.queryByRole("button", { name: planned.name })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: template.name })).toHaveAttribute(
    "title",
    template.key,
  );
  await user.clear(search);
  await user.clear(editor);
  await user.type(editor, baseline.body);
  expect(screen.queryByText("未保存修改")).not.toBeInTheDocument();
  await user.clear(editor);
  await user.type(editor, "新的校对指令");
  expect(screen.getByRole("button", { name: "使用记录" })).toBeDisabled();
  expect(screen.queryByRole("textbox", { name: "修改说明" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "放弃修改" })).toBeVisible();
  expect(saves).toBe(0);
  await user.click(directory.getByRole("button", { name: /业务模板/ }));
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
  expect(screen.getAllByText("未保存修改").length).toBeGreaterThan(0);
  expect(screen.queryByRole("combobox", { name: "当前对比版本" })).not.toBeInTheDocument();
  expect(screen.getByText("基于 V1 编辑")).toBeVisible();
  expect(screen.getByText("新的").tagName).toBe("INS");
  await user.click(screen.getByRole("button", { name: "提示词正文" }));
  await user.click(screen.getByRole("button", { name: /业务模板/ }));
  await user.click(screen.getByRole("button", { name: "语义分段" }));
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
    key: "PT-010",
    name: "下播整场总结",
    integration: "offline",
    revision: 2,
    published_version_id: "00000000-0000-4000-8000-000000000120",
  };
  let baseline: PromptVersion = {
    id: template.published_version_id ?? "",
    template_id: template.id,
    revision: 1,
    state: "published",
    body: "原总结规则",
    model_role: "fast",
    schema_ref: "schemas/ai/report.schema.json",
    output_schema: { type: "object" },
    required_payload_keys: ["content_meta", "timeline", "coverage", "intelligence"],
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
    body: "新总结规则",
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
      expect(data.envelope).toMatchObject({ payload: { edition: "详述", timeline: ["原始材料"] } });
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
        task_code: "PT-010",
        created_at: baseline.created_at,
        mode: "replay",
        reason: null,
        result: {
          mode: "replay",
          task_code: "PT-010",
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
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  const timeline = within(await screen.findByRole("list", { name: "版本历史" }));
  expect(timeline.getByRole("button", { name: /已发布 V1/ })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.getByRole("button", { name: /打开版本历史/ })).toHaveFocus());
  expect(screen.getByRole("button", { name: "新建评测" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "评测历史" }));
  expect(await screen.findByText("暂无评测记录")).toBeVisible();
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  await user.click(await screen.findByRole("button", { name: /草稿 V2/ }));
  expect(screen.queryByText(/发布前需通过离线回放校验/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "新建评测" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "确认发布" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("历史输入版本 ID")).not.toBeInTheDocument();
  expect(sampleRequests).toBe(0);
  await user.click(screen.getByRole("button", { name: "新建评测" }));
  expect(await screen.findByRole("dialog", { name: "新建 A/B 评测" })).toBeVisible();
  expect(screen.queryByLabelText("本次费用上限")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /真实模型/ })).toBeNull();
  const phases = within(screen.getByRole("tablist", { name: "回放阶段" }));
  const tab = (name: string) => phases.getByRole("tab", { name });
  const input = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "历史输入 envelope" });
  expect(phases.getAllByRole("tab").map((t) => t.textContent)).toEqual([
    "分章分页",
    "中间归并",
    "概览",
    "详述",
  ]);
  expect(tab("分章分页")).toBeDisabled();
  expect(tab("中间归并")).toBeDisabled();
  expect(tab("概览")).toHaveAttribute("aria-selected", "true");
  const initial = JSON.parse(input.value) as { payload: Record<string, unknown> };
  expect(initial.payload.edition).toBe("概览");
  await user.click(tab("概览"));
  await user.keyboard("{ArrowRight}");
  expect(tab("详述")).toHaveFocus();
  expect(JSON.parse(input.value)).toEqual({
    ...initial,
    payload: { ...initial.payload, edition: "详述" },
  });
  await user.keyboard("{ArrowRight}");
  expect(tab("概览")).toHaveFocus();
  expect(JSON.parse(input.value)).toEqual(initial);
  fireEvent.change(input, { target: { value: "{" } });
  for (const phase of phases.getAllByRole("tab")) expect(phase).toBeDisabled();
  expect(input).toHaveValue("{");
  expect(input).toHaveAccessibleDescription(/补全历史输入/);
  const edited = {
    ...initial,
    payload: { ...initial.payload, edition: "补充", timeline: ["原始材料"] },
  };
  for (const edition of ["综述", "补充"]) {
    const raw = JSON.stringify({ ...edited, payload: { ...edited.payload, edition } });
    fireEvent.change(input, { target: { value: raw } });
    expect(phases.getAllByRole("tab")).toHaveLength(5);
    expect(phases.getByRole("tab", { selected: true })).toHaveTextContent(edition + "（旧版）");
    expect(input).toHaveValue(raw);
  }
  await user.click(tab("详述"));
  expect(phases.queryByRole("tab", { name: /旧版/ })).toBeNull();
  expect(JSON.parse(input.value)).toEqual({
    ...edited,
    payload: { ...edited.payload, edition: "详述" },
  });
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
  const submit = screen.getByRole("button", { name: "开始离线 A/B 校验" });
  expect(submit).toBeEnabled();
  const candidate = screen.getByLabelText("B 候选输出 JSON");
  fireEvent.change(candidate, { target: { value: "[]" } });
  expect(candidate).toBeInvalid();
  expect(submit).toBeDisabled();
  fireEvent.change(candidate, { target: { value: '{"sections":[]}' } });
  expect(submit).toBeEnabled();
  fireEvent.change(input, { target: { value: JSON.stringify({ ...edited, payload: [] }) } });
  expect(tab("概览")).toBeDisabled();
  expect(submit).toBeDisabled();
  fireEvent.change(input, {
    target: { value: JSON.stringify({ ...edited, task_code: "PT-027" }) },
  });
  expect(input).toHaveAccessibleDescription(/task_code 应为 PT-010/);
  expect(phases.queryByRole("tab", { selected: true })).toBeNull();
  expect(tab("详述")).toBeDisabled();
  expect(submit).toBeDisabled();
  const chapterRows = [{ heading: "主题", anchor_refs: ["s1"] }];
  for (const payload of [
    { timeline: chapterRows, content_meta: { anchor_coverage: "all-v1" } },
    { timeline: chapterRows },
  ]) {
    const raw = JSON.stringify({ ...initial, payload });
    fireEvent.change(input, { target: { value: raw } });
    expect(phases.getByRole("tab", { selected: true })).toHaveTextContent(
      payload.content_meta ? "分章分页" : "中间归并",
    );
    for (const phase of phases.getAllByRole("tab")) expect(phase).toBeDisabled();
    expect(input).toHaveValue(raw);
    expect(submit).toBeEnabled();
  }
  const wrongPhase = JSON.stringify({
    ...edited,
    payload: { ...edited.payload, edition: "分章分页" },
  });
  fireEvent.change(input, { target: { value: wrongPhase } });
  expect(input).toHaveValue(wrongPhase);
  expect(phases.queryByRole("tab", { selected: true })).toBeNull();
  expect(tab("概览")).toHaveAttribute("tabindex", "0");
  expect(submit).toBeDisabled();
  await user.click(tab("详述"));
  expect(submit).toBeEnabled();
  await user.click(submit);
  await waitFor(() => expect(screen.getByRole("button", { name: "确认发布" })).toBeEnabled());
  expect(await screen.findByRole("button", { name: "评测历史" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByText("发布证据已齐备，共 1 条有效记录")).toBeVisible();
  const evidenceRow = document.getElementById("review-00000000-0000-4000-8000-000000000320");
  if (!evidenceRow) throw new Error("新建评测应出现在评测历史");
  expect(evidenceRow).toHaveAttribute("aria-current", "true");
  expect(within(evidenceRow).getByText("下播整场总结")).toBeVisible();
  expect(within(evidenceRow).getByText("随发布提交")).toBeVisible();
  expect(within(evidenceRow).getByText("V1 → V2")).toBeVisible();
  expect(within(evidenceRow).getByText("离线回放")).toBeVisible();
  expect(within(evidenceRow).getByRole("link")).toHaveAttribute(
    "href",
    `/tasks/00000000-0000-4000-8000-000000000320?from=review-directory&reviewTemplate=${template.id}&reviewVersion=${draft.id}&reviewTask=00000000-0000-4000-8000-000000000320`,
  );
  const records = within(screen.getByRole("list", { name: "评测记录" }));
  expect(records.queryByText("发布基线 A")).not.toBeInTheDocument();
  expect(records.queryByText("候选版本 B")).not.toBeInTheDocument();
  expect(records.queryByText("示例模型")).not.toBeInTheDocument();
  const oldRow = document.getElementById("review-old-test");
  if (!oldRow) throw new Error("历史评测记录应出现");
  expect(oldRow).not.toHaveAttribute("aria-current");
  expect(within(oldRow).getByText("#old-base → V2")).toBeVisible();
  expect(within(oldRow).queryByText("随发布提交")).toBeNull();
  await user.click(screen.getByRole("button", { name: "确认发布" }));
  const dialog = await screen.findByRole("dialog");
  await user.type(within(dialog).getByRole("textbox", { name: "人工确认说明" }), "已核对");
  await user.click(within(dialog).getByRole("button", { name: "发布" }));
  await waitFor(() => expect(published).toBe(true));
  await user.click(await screen.findByRole("button", { name: /打开版本历史/ }));
  await user.click(await screen.findByRole("button", { name: /历史版本 V1/ }));
  const rollback = await screen.findByRole("button", { name: "回滚至此版本" });
  await user.click(screen.getByRole("button", { name: "提示词正文" }));
  expect(screen.getByRole("textbox", { name: "模板正文" })).toBeDisabled();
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

function withDraft(
  key: "PT-025" | "PT-010" = "PT-025",
  { draftCount = 1, failFirst = false, publishedFirst = false } = {},
) {
  const template: PromptTemplate = {
    id: "00000000-0000-4000-8000-000000000025",
    key,
    name: key === "PT-010" ? "下播整场总结" : "逐字稿校对",
    integration: "pilot",
    revision: 2 + draftCount + Number(publishedFirst),
    published_version_id: "00000000-0000-4000-8000-000000000225",
  };
  const base: PromptVersion = {
    id: template.published_version_id ?? "",
    template_id: template.id,
    revision: publishedFirst ? template.revision : 2,
    state: "published",
    body: "当前发布指令",
    model_role: "fast",
    schema_ref: "schemas/ai/report.schema.json",
    output_schema: {},
    required_payload_keys:
      key === "PT-010" ? ["content_meta", "timeline", "coverage", "intelligence"] : ["segments"],
    allowed_modes: ["pipeline"],
    created_at: "2026-12-21T00:00:00Z",
    change_reason: null,
    etag: "published",
  };
  const drafts = Array.from({ length: draftCount }, (_, index): PromptVersion => {
    const revision = 2 + draftCount - index;
    return {
      ...base,
      id: `00000000-0000-4000-8000-${String(revision).padStart(10, "0")}25`,
      revision,
      state: "draft",
      body: `单独保存的测试草稿 V${revision}`,
      change_reason: "测试",
      etag: `draft-${revision}`,
    };
  });
  const [latest] = drafts;
  if (!latest) throw new Error("测试至少需要一份草稿");
  const versions = publishedFirst ? [base, ...drafts] : [...drafts, base];
  const requests: string[] = [];
  server.use(
    http.get("*/api/v1/prompts", () => HttpResponse.json({ items: [template], next_cursor: null })),
    http.get("*/api/v1/prompts/:id/versions", ({ request }) => {
      const query = new URL(request.url).searchParams;
      const archived = query.get("discarded_only") === "true";
      const matching = versions.filter((row) => (row.state === "discarded") === archived);
      const cursor = Number(query.get("cursor") ?? Infinity);
      const limit = Number(query.get("limit") ?? 50);
      const rows = matching.filter((row) => row.revision < cursor);
      const items = rows.slice(0, limit);
      return HttpResponse.json({
        items,
        total_count: matching.length,
        next_cursor: rows.length > limit ? String(items.at(-1)?.revision) : null,
      });
    }),
    http.get("*/api/v1/prompt-versions/:id", ({ params }) =>
      HttpResponse.json(versions.find((row) => row.id === params.id)),
    ),
    http.post("*/api/v1/prompt-versions/:id/discard", async ({ request, params }) => {
      const draft = drafts.find((row) => row.id === params.id);
      if (draft?.state !== "draft") return new HttpResponse(null, { status: 409 });
      expect(request.headers.get("If-Match")).toBe(draft.etag);
      expect(request.headers.get("X-CSRF-Token")).toBeTruthy();
      expect(await request.json()).toEqual({ expected_published_version_id: base.id });
      requests.push(request.headers.get("Idempotency-Key") ?? "");
      if (failFirst && requests.length === 1)
        return HttpResponse.json({ detail: "服务暂时不可用" }, { status: 503 });
      draft.state = "discarded";
      return HttpResponse.json({ ok: true });
    }),
  );
  window.history.replaceState({}, "", "/prompts");
  render(<App />);
  return { base, draft: latest, requests };
}

it("整场总结保留离线输入，历史参考只带入版本，切换评测方式清空授权额度", async () => {
  const user = userEvent.setup();
  const versionId = "00000000-0000-4000-8000-000000000420";
  server.use(
    http.get("*/api/v1/prompts/:id/tests", () => HttpResponse.json({ items: [] })),
    http.get("*/api/v1/prompts/:id/samples", () =>
      HttpResponse.json({
        items: [
          {
            id: "run",
            task_code: "PT-010",
            content_id: "live",
            content_title: "复盘 · 分章分页",
            provider: "deepseek",
            created_at: "2026-12-21T00:00:00Z",
            input_version_ids: [versionId],
          },
        ],
      }),
    ),
  );
  withDraft("PT-010");
  const button = (name: string | RegExp) => screen.findByRole("button", { name });
  await user.click(await button(/打开版本历史/));
  await user.click(await button(/草稿 V3/));
  await user.click(await button("新建评测"));
  await user.selectOptions(await screen.findByLabelText("历史运行"), "run");
  await user.type(screen.getByLabelText("本次费用上限"), "0.1");
  await user.click(await button(/离线回放/));
  await user.click(screen.getByRole("tab", { name: "详述" }));
  const input = screen.getByLabelText<HTMLTextAreaElement>("历史输入 envelope").value;
  await user.selectOptions(screen.getByLabelText("历史运行参考"), "run");
  expect(screen.getByLabelText("历史输入版本 ID")).toHaveValue(versionId);
  expect(screen.getByLabelText("历史输入 envelope")).toHaveValue(input);
  await user.click(await button(/真实模型/));
  expect(screen.queryByLabelText("回放阶段")).toBeNull();
  expect(screen.getByLabelText("本次费用上限")).toHaveValue(null);
  expect(await button("授权并开始真实 A/B 测试")).toBeDisabled();
  await user.click(await button(/离线回放/));
  expect(screen.getByRole("tab", { name: "详述", selected: true })).toBeVisible();
  expect(screen.getByLabelText("历史输入 envelope")).toHaveValue(input);
});

it("从版本历史进入放弃修改确认时焦点留在弹窗，继续编辑保留草稿", async () => {
  const user = userEvent.setup();
  withDraft("PT-025");
  const editor = await screen.findByRole("textbox", { name: "模板正文" });
  await user.type(editor, "待保存的修改");
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  await user.click(await screen.findByRole("button", { name: /草稿 V3/ }));
  const confirm = await screen.findByRole("dialog", { name: "放弃未保存的修改？" });
  const cancel = within(confirm).getByRole("button", { name: "继续编辑" });
  await waitFor(() => expect(cancel).toHaveFocus());
  await user.keyboard("{Enter}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: "模板正文" }).value).toContain(
    "待保存的修改",
  );
});

it("草稿丢弃需确认，阻止丢失本地修改，失败重试沿用幂等键，成功回到发布版并可只读查看", async () => {
  const user = userEvent.setup();
  const { base, draft, requests } = withDraft("PT-025", { failFirst: true });
  const button = (name: string | RegExp) => screen.findByRole("button", { name });
  await user.click(await button(/打开版本历史，当前为已发布 V2/));
  expect(screen.getAllByRole("button", { name: /^丢弃 V/ })).toHaveLength(1);
  await user.click(await button(/草稿 V3/));
  const editor = await screen.findByRole("textbox", { name: "模板正文" });
  expect(await button("丢弃草稿")).toBeEnabled();
  await user.type(editor, "本地编辑");
  expect(await button("丢弃草稿")).toBeDisabled();
  await user.click(await button(/打开版本历史/));
  expect(await button("丢弃 V3 草稿")).toBeDisabled();
  await user.keyboard("{Escape}");
  expect(editor).toHaveValue(draft.body + "本地编辑");
  await user.click(await button("放弃修改"));
  await user.click(await button("放弃修改"));
  await user.click(await button("丢弃草稿"));
  expect(await screen.findByRole("dialog", { name: "丢弃草稿 V3？" })).toHaveTextContent(
    draft.change_reason ?? "",
  );
  await user.click(await button("取消"));
  expect(requests).toHaveLength(0);
  await user.click(await button("丢弃草稿"));
  await user.click(await button("确认丢弃"));
  expect(await screen.findByText("服务暂时不可用")).toBeVisible();
  await user.click(await button("确认丢弃"));
  expect(await screen.findByDisplayValue(base.body)).toBeVisible();
  expect(requests).toHaveLength(2);
  expect(requests[0]).toBeTruthy();
  expect(requests[1]).toBe(requests[0]);
  await user.click(await button(/打开版本历史/));
  expect(screen.queryByRole("button", { name: /草稿 V3/ })).not.toBeInTheDocument();
  await user.click(await button("已丢弃"));
  await user.click(await screen.findByText("已丢弃 V3"));
  expect(await screen.findByText(draft.body)).toBeVisible();
  expect(screen.queryByRole("button", { name: /^丢弃 V/ })).not.toBeInTheDocument();
});

it("发布版主区没有丢弃操作，历史列表可直接丢弃另一份草稿", async () => {
  const user = userEvent.setup();
  const { base, requests } = withDraft("PT-025", { failFirst: true });
  await screen.findByDisplayValue(base.body);
  expect(screen.queryByRole("button", { name: "丢弃草稿" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  await user.click(await screen.findByRole("button", { name: "丢弃 V3 草稿" }));
  expect(await screen.findByRole("dialog", { name: "丢弃草稿 V3？" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "确认丢弃" }));
  expect(await screen.findByText("服务暂时不可用")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "确认丢弃" }));
  const history = within(await screen.findByRole("dialog", { name: "版本历史" }));
  expect(await history.findByRole("status")).toHaveTextContent("已丢弃草稿 V3");
  await waitFor(() => expect(history.queryByRole("button", { name: "丢弃 V3 草稿" })).toBeNull());
  expect(history.getByRole("button", { name: /已发布 V2/ })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await user.keyboard("{Escape}");
  expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue(base.body);
  expect(requests).toHaveLength(2);
  expect(requests[1]).toBe(requests[0]);
});

it("第二页连续丢弃保留版本抽屉和滚动位置，仅丢弃选中草稿时回到发布版", async () => {
  const user = userEvent.setup();
  const { base, requests } = withDraft("PT-010", { draftCount: 18 });
  await user.click(await screen.findByRole("button", { name: /打开版本历史/ }));
  await user.click(await screen.findByRole("button", { name: "下一页" }));
  await user.click(await screen.findByRole("button", { name: /草稿 V3/ }));
  await user.click(await screen.findByRole("button", { name: /打开版本历史，当前为草稿 V3/ }));
  const sheet = await screen.findByRole("dialog", { name: "版本历史" });
  const history = within(sheet);
  const body = sheet.querySelector('[data-dialog-section="body"]');
  if (!body) throw new Error("缺少版本历史滚动区");
  body.scrollTop = 128;

  for (const [revision, message, selected] of [
    [4, "丢弃后仍保留当前查看的版本。", /草稿 V3/],
    [3, "丢弃后将切回当前发布版。", /已发布 V2/],
  ] as const) {
    const name = `丢弃 V${revision} 草稿`;
    await user.click(await history.findByRole("button", { name }));
    const confirmation = await screen.findByRole("dialog", { name: `丢弃草稿 V${revision}？` });
    expect(confirmation).toHaveTextContent(message);
    await user.click(within(confirmation).getByRole("button", { name: "确认丢弃" }));
    await waitFor(() => expect(confirmation).not.toBeInTheDocument());
    expect(sheet).toBeVisible();
    expect(await history.findByRole("status")).toHaveTextContent(`已丢弃草稿 V${revision}`);
    await waitFor(() => expect(history.queryByRole("button", { name })).toBeNull());
    expect(history.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 2 / 2 页");
    const next = history.getByRole("button", { name: selected });
    expect(next).toHaveAttribute("aria-pressed", "true");
    expect(next).toHaveFocus();
    expect(body).toBeInTheDocument();
    expect(body.scrollTop).toBe(128);
  }
  expect(requests).toHaveLength(2);
  expect(requests[0]).not.toBe(requests[1]);
  await user.keyboard("{Escape}");
  expect(await screen.findByRole("textbox", { name: "模板正文" })).toHaveValue(base.body);
});

it("丢弃末页唯一草稿后保留抽屉并显示上一页", async () => {
  const user = userEvent.setup();
  withDraft("PT-010", { draftCount: 10, publishedFirst: true });
  await user.click(await screen.findByRole("button", { name: /打开版本历史/ }));
  const sheet = within(await screen.findByRole("dialog", { name: "版本历史" }));
  await user.click(await sheet.findByRole("button", { name: "下一页" }));
  await user.click(await sheet.findByRole("button", { name: "丢弃 V3 草稿" }));
  await user.click(await screen.findByRole("button", { name: "确认丢弃" }));
  expect(await sheet.findByRole("button", { name: /已发布 V13/ })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(sheet.getAllByRole("listitem")).toHaveLength(10);
  expect(sheet.queryByRole("navigation", { name: "分页" })).toBeNull();
});

it("旧链接不能打开仅供模拟的问答模板", async () => {
  const id = "00000000-0000-4000-8000-000000000020";
  server.use(
    http.get("*/api/v1/prompts", () =>
      HttpResponse.json({
        items: [
          { id, key: "PT-020", name: "知识库问答", integration: "offline" },
          { id: "summary", key: "PT-010", name: "下播整场总结", integration: "offline" },
        ],
        next_cursor: null,
      }),
    ),
  );
  window.history.replaceState({}, "", `/prompts/${id}`);
  render(<App />);
  expect(await screen.findByText(/该模板不在当前业务目录中/)).toBeVisible();
  expect(screen.queryByText("知识库问答")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "下播整场总结" })).toBeVisible();
});

it("整场总结分阶段编辑并保留公共规则，不再提供历史总结入口", async () => {
  const user = userEvent.setup();
  const template: PromptTemplate = {
    id: "00000000-0000-4000-8000-000000000010",
    key: "PT-010",
    name: "下播整场总结",
    integration: "pilot",
    revision: 6,
    published_version_id: "00000000-0000-4000-8000-000000000016",
  };
  const version: PromptVersion = {
    id: template.published_version_id ?? "",
    template_id: template.id,
    revision: 6,
    state: "published",
    body: "专题版 v1.2.4\n【综述】\n观点\n【补充】\n问答\n【详述】\n经历\n【分章】\n分章规则\n【输出】\n格式",
    model_role: "fast",
    schema_ref: "schemas/ai/report.schema.json",
    output_schema: {},
    required_payload_keys: [],
    allowed_modes: ["pipeline"],
    created_at: "2026-12-21T00:00:00Z",
    change_reason: null,
    etag: "fixture",
  };
  server.use(
    http.get("*/api/v1/prompts", () => HttpResponse.json({ items: [template], next_cursor: null })),
    http.get("*/api/v1/prompts/:id/versions", () =>
      HttpResponse.json({ items: [version], next_cursor: null }),
    ),
    http.get("*/api/v1/prompt-versions/:id", () => HttpResponse.json(version)),
    http.get("*/api/v1/prompts/:id/tests", () => HttpResponse.json({ items: [] })),
  );
  window.history.replaceState({}, "", "/prompts");
  render(<App />);
  const group = within(await screen.findByRole("group", { name: "编辑总结阶段" }));
  await user.click(group.getByRole("button", { name: "详述" }));
  const editor = screen.getByRole("textbox", { name: "模板正文" });
  expect(editor).toHaveValue("经历");
  await user.type(editor, "和条件");
  if (!(editor instanceof HTMLTextAreaElement)) throw new Error("未找到正文");
  editor.setSelectionRange(1, 4, "backward");
  await user.click(group.getByRole("button", { name: "全文" }));
  expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue(
    version.body.replace("经历", "经历和条件"),
  );
  await user.click(group.getByRole("button", { name: "详述" }));
  expect(screen.getByRole("textbox", { name: "模板正文" })).toMatchObject({
    selectionStart: 1,
    selectionEnd: 4,
    selectionDirection: "backward",
  });
  await user.click(screen.getByRole("textbox", { name: "模板正文" }));
  await user.keyboard("{End}{Backspace}{Backspace}{Backspace}");
  expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue("经历");
  expect(screen.queryByRole("button", { name: /历史总结/ })).not.toBeInTheDocument();
});

it("在提示词模板中编辑并保存模型设置", async () => {
  const user = userEvent.setup();
  const template: PromptTemplate = {
    id: "00000000-0000-4000-8000-000000000025",
    key: "PT-025",
    name: "逐字稿校对",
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
    required_payload_keys: ["segments"],
    allowed_modes: ["pipeline"],
    created_at: "2026-12-20T00:00:00Z",
    change_reason: null,
    etag: "fixture-published",
  };
  let published: ApiSchemas["ExternalServicePolicyVersion"] = {
    revision: 1,
    published_at: "2026-12-21T00:00:00Z",
    state: "published",
    policy: {
      paused: false,
      disabled_provider_ids: [],
      scope: "authorized",
      scope_ids: [],
      daily_limit: null,
      monthly_limit: null,
    },
  };
  server.use(
    http.get("*/api/v1/prompts", () => HttpResponse.json({ items: [template], next_cursor: null })),
    http.get("*/api/v1/prompts/:id/versions", () =>
      HttpResponse.json({ items: [baseline], next_cursor: null }),
    ),
    http.get("*/api/v1/prompt-versions/:id", () => HttpResponse.json(baseline)),
    http.get("*/api/v1/external-services", () =>
      HttpResponse.json({
        a_share_provider: "hithink",
        scenes: [
          {
            code: "PT-025",
            name: "实时校对",
            integration: "pilot",
            vision: false,
            defaults: {
              model: "flash",
              thinking: false,
              max_tokens: 2500,
              timeout_seconds: 45,
              upgrade_chars: 0,
              comparisons: {},
            },
          },
        ],
        scene_spend: [],
        catalog: [
          {
            key: "deepseek.pro",
            name: "DeepSeek Pro",
            provider: "deepseek",
            category: "ai",
            capabilities: ["chat"],
            model_ids: ["deepseek-v4-pro"],
            endpoint: "https://api.deepseek.com/chat/completions",
            purpose: "按需处理高复杂度财经推理",
            credential_fields: ["API Key"],
            poc: null,
            qualification: "可选升级模型",
            registration_ids: ["00000000-0000-4000-8000-000000000091"],
            registered_active: true,
            source_selected: null,
          },
        ],
        providers: [],
        published,
        budget: {
          currency: "CNY",
          daily_limit: null,
          monthly_limit: null,
          day_spent: "0.00",
          month_spent: "0.00",
          day_reserved: "0.00",
          month_reserved: "0.00",
          revision: 1,
        },
      }),
    ),
    http.post("*/api/v1/external-services/versions", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalServicePolicyWrite"];
      expect(body.policy.routes?.["PT-025"]).toMatchObject({ model: "pro", thinking: true });
      published = {
        revision: published.revision + 1,
        published_at: "2026-12-22T00:00:00Z",
        state: "published",
        policy: body.policy,
      };
      return HttpResponse.json(published);
    }),
  );
  window.history.replaceState({}, "", "/prompts/" + template.id);
  render(<App />);
  await screen.findByRole("textbox", { name: "模板正文" });
  await user.click(screen.getByRole("button", { name: "模型设置" }));
  const sheet = await screen.findByRole("dialog", { name: "模型设置" });
  expect(sheet).toBeVisible();
  expect(sheet.querySelector("details")).toBeNull();
  expect(await screen.findByLabelText("输出上限（Token）")).toBeVisible();
  expect(screen.getByText("人工对照评测")).toBeVisible();
  await user.selectOptions(await screen.findByLabelText("默认模型"), "pro");
  await user.selectOptions(screen.getByLabelText("深度思考"), "true");
  expect(screen.queryByRole("button", { name: "确认保存" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "保存设置" }));
  await waitFor(() => expect(published.revision).toBe(2));
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "模型设置" })).not.toBeInTheDocument(),
  );
});

it("目录只有一类模板时直接列出，不显示分组", async () => {
  const template: PromptTemplate = {
    id: "00000000-0000-4000-8000-000000000025",
    key: "PT-025",
    name: "逐字稿校对",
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
  server.use(
    http.get("*/api/v1/prompts", () =>
      HttpResponse.json({
        items: [
          template,
          { ...template, id: "layout", key: "PT-026", name: "语义分段" },
          { ...template, id: "delta", key: "PT-003", name: "实时主题时间轴" },
        ],
        next_cursor: null,
      }),
    ),
    http.get("*/api/v1/prompts/:id/versions", () =>
      HttpResponse.json({ items: [baseline], next_cursor: null }),
    ),
    http.get("*/api/v1/prompt-versions/:id", () => HttpResponse.json(baseline)),
  );
  window.history.replaceState({}, "", "/prompts");
  render(<App />);
  const directory = within(await screen.findByRole("complementary", { name: "模板目录" }));
  expect(directory.queryByRole("button", { name: /业务模板|离线接入/ })).not.toBeInTheDocument();
  expect(directory.getByRole("button", { name: template.name })).toBeVisible();
  expect(directory.getByRole("button", { name: "语义分段" })).toBeVisible();
  expect(directory.getByRole("button", { name: "实时主题时间轴" })).toBeVisible();
});

it("切换提示词模板时保留当前编辑页签", async () => {
  const user = userEvent.setup();
  const templates: PromptTemplate[] = [
    {
      id: "00000000-0000-4000-8000-000000000025",
      key: "PT-025",
      name: "逐字稿校对",
      integration: "pilot",
      revision: 1,
      published_version_id: "00000000-0000-4000-8000-000000000125",
    },
    {
      id: "00000000-0000-4000-8000-000000000026",
      key: "PT-026",
      name: "语义分段",
      integration: "pilot",
      revision: 1,
      published_version_id: "00000000-0000-4000-8000-000000000126",
    },
  ];
  const versions = templates.map((template): PromptVersion => ({
    id: template.published_version_id ?? "",
    template_id: template.id,
    revision: 1,
    state: "published",
    body: template.name + "正文",
    model_role: "fast",
    schema_ref: "schemas/ai/fixture.schema.json",
    output_schema: { type: "object" },
    required_payload_keys: [],
    allowed_modes: ["pipeline"],
    created_at: "2026-12-20T00:00:00Z",
    change_reason: null,
    etag: template.key + "-etag",
  }));
  server.use(
    http.get("*/api/v1/prompts", () => HttpResponse.json({ items: templates, next_cursor: null })),
    http.get("*/api/v1/prompts/:id/versions", ({ params }) => {
      const version = versions.find((item) => item.template_id === params.id);
      return HttpResponse.json({ items: version ? [version] : [], next_cursor: null });
    }),
    http.get("*/api/v1/prompt-versions/:id", ({ params }) => {
      const version = versions.find((item) => item.id === params.id);
      return version ? HttpResponse.json(version) : new HttpResponse(null, { status: 404 });
    }),
  );
  window.history.replaceState({}, "", "/prompts");
  render(<App />);
  await screen.findByRole("textbox", { name: "模板正文" });
  await user.click(screen.getByRole("button", { name: "版本对比" }));
  expect(screen.getByRole("button", { name: "版本对比" })).toHaveAttribute("aria-pressed", "true");
  const directory = within(screen.getByRole("complementary", { name: "模板目录" }));
  await user.click(directory.getByRole("button", { name: "语义分段" }));
  await waitFor(() =>
    expect(directory.getByRole("button", { name: "语义分段" })).toHaveAttribute(
      "aria-pressed",
      "true",
    ),
  );
  expect(screen.getByRole("button", { name: "版本对比" })).toHaveAttribute("aria-pressed", "true");
});

it("从对比返回保留正文选区，确认放弃后重开不恢复已放弃的正文和选区", async () => {
  const user = userEvent.setup();
  const { base, requests } = withDraft();
  const editor = await screen.findByRole("textbox", { name: "模板正文" });
  if (!(editor instanceof HTMLTextAreaElement)) throw new Error("未找到正文");
  await user.type(editor, "未保存副本");
  editor.setSelectionRange(1, 3, "backward");
  await user.click(screen.getByRole("button", { name: "版本对比" }));
  const saved = useLayoutStore.getState().viewStates["/prompts"]?.values["prompt-position:全文"];
  expect(saved).toBeTruthy();
  expect(saved).not.toContain("未保存副本");
  const back = screen.getByRole("button", { name: "提示词正文" });
  await user.click(back);
  expect(back).toHaveFocus();
  expect(screen.getByRole("textbox", { name: "模板正文" })).toMatchObject({
    selectionStart: 1,
    selectionEnd: 3,
    selectionDirection: "backward",
  });
  await user.click(screen.getByRole("button", { name: "关闭 提示词工程" }));
  await user.click(screen.getByRole("button", { name: "放弃并关闭" }));
  await user.click(await screen.findByRole("button", { name: "重新打开关闭的标签" }));
  const restored = await screen.findByRole("textbox", { name: "模板正文" });
  expect(restored).toHaveValue(base.body);
  expect(restored).not.toMatchObject({ selectionStart: 1, selectionEnd: 3 });
  expect(requests).toHaveLength(0);
});

it("刷新仅在同版本且边界有效时恢复，损坏的位置不干扰读取", async () => {
  const user = userEvent.setup();
  const { base } = withDraft();
  const editor = await screen.findByRole("textbox", { name: "模板正文" });
  if (!(editor instanceof HTMLTextAreaElement)) throw new Error("未找到正文");
  editor.setSelectionRange(2, 4, "forward");
  window.dispatchEvent(new Event("pagehide"));
  const key = "prompt-position:全文";
  const store = useLayoutStore.getState();
  const saved = JSON.parse(store.viewStates["/prompts"]?.values[key] ?? "null") as Record<
    string,
    unknown
  >;
  expect(saved).toMatchObject({ start: 2, end: 4 });
  for (const patch of [
    { revision: "失效版本" },
    { end: 9999999 },
    { direction: "未知" },
    { line: 1.5 },
    { fraction: null },
  ]) {
    await user.click(screen.getByRole("button", { name: "版本对比" }));
    store.setTabValue("/prompts", key, JSON.stringify({ ...saved, ...patch }));
    await user.click(screen.getByRole("button", { name: "提示词正文" }));
    const restored = screen.getByRole("textbox", { name: "模板正文" });
    expect(restored).toHaveValue(base.body);
    expect(restored).not.toMatchObject({ selectionStart: 2, selectionEnd: 4 });
  }
});
