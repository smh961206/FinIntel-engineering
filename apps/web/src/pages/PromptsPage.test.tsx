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
        items: [planned, { ...template, revision: draft?.revision ?? 1 }],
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
  const editor = await screen.findByRole("textbox", { name: "模板正文" });
  expect(editor).toHaveValue(baseline.body);
  expect(screen.getByText("受控试用 · 1")).toBeVisible();
  await user.clear(editor);
  await user.type(editor, "新的校对指令");
  await user.type(screen.getByRole("textbox", { name: "修改说明" }), "加强术语");
  await user.click(screen.getByRole("button", { name: /PT-022\s*深度研究/ }));
  const dialog = await screen.findByRole("dialog");
  await user.click(within(dialog).getByRole("button", { name: "继续编辑" }));
  expect(editor).toHaveValue("新的校对指令");
  await user.click(screen.getByRole("button", { name: "保存草稿" }));
  await waitFor(() => expect(saves).toBe(1));
  await waitFor(() => expect(screen.queryByText("未保存修改")).not.toBeInTheDocument());
  await user.click(screen.getByRole("button", { name: "版本对比" }));
  expect(await screen.findByText("原始校对指令")).toBeVisible();
  expect(screen.getByText("新的校对指令")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "编译预览" }));
  await user.click(screen.getByRole("button", { name: "编译检查" }));
  expect(await screen.findByText("编译后的校对规则")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "提示词正文" }));
  await user.type(screen.getByRole("textbox", { name: "模板正文" }), "未保存");
  await user.click(screen.getByRole("button", { name: "关闭 提示词工程" }));
  expect(await screen.findByText("关闭包含未保存提示词的标签？")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "取消关闭" }));
  expect(screen.getByRole("textbox", { name: "模板正文" })).toHaveValue("新的校对指令未保存");
});
