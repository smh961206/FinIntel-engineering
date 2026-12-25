import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it } from "vitest";
import { App } from "../App";
import type { ApiSchemas } from "../api/client";
import type { PromptTemplate, PromptVersion } from "../api/prompts";
import { useLayoutStore } from "../stores/layoutStore";
import { server } from "../test/server";

let originalLayout: ReturnType<typeof useLayoutStore.getState>;

beforeEach(() => {
  originalLayout = useLayoutStore.getState();
});

afterEach(() => {
  useLayoutStore.setState(originalLayout, true);
  window.localStorage.removeItem("finintel-layout-v1");
});

it("总结模型设置保留四画像，能在存在旧草稿时保存并关闭", async () => {
  const user = userEvent.setup();
  const publishedVersionId = "00000000-0000-4000-8000-000000000110";
  const template: PromptTemplate = {
    id: "00000000-0000-4000-8000-000000000010",
    key: "PT-010",
    name: "下播整场总结",
    integration: "pilot",
    revision: 1,
    published_version_id: publishedVersionId,
  };
  const baseline: PromptVersion = {
    id: publishedVersionId,
    template_id: template.id,
    revision: 1,
    state: "published",
    body: "专题版 v1.3.0\n【综述】\n观点\n【补充】\n问答\n【详述】\n经历\n【分章】\n分章规则\n【输出】\n格式",
    model_role: "fast",
    schema_ref: "schemas/ai/report.schema.json",
    output_schema: { type: "object" },
    required_payload_keys: ["content_meta", "timeline", "coverage", "intelligence"],
    allowed_modes: ["pipeline"],
    created_at: "2026-12-20T00:00:00Z",
    change_reason: null,
    etag: "fixture-published",
  };
  const profile: ApiSchemas["RequestProfile"] = {
    model: "flash",
    thinking: false,
    max_tokens: 16384,
    timeout_seconds: 120,
    upgrade_chars: 0,
    comparisons: {},
  };
  const profiles = {
    chapter_page: profile,
    chapter_merge: { ...profile, max_tokens: 8192, timeout_seconds: 90 },
    overview: { ...profile, thinking: true, max_tokens: 8192, timeout_seconds: 120 },
    detail: { ...profile, thinking: true, timeout_seconds: 180 },
  };
  let published: ApiSchemas["ExternalServicePolicyVersion"] = {
    revision: 36,
    published_at: "2026-12-25T00:00:00Z",
    state: "published",
    policy: {
      routes: { "PT-010": { ...profile, ...profiles.chapter_merge, profiles } },
      paused: false,
      disabled_provider_ids: [],
      scope: "authorized",
      scope_ids: [],
      daily_limit: null,
      monthly_limit: null,
    },
  };
  let posted: ApiSchemas["ExternalServicePolicyWrite"] | null = null;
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
            code: "PT-010",
            name: "下播整场总结",
            integration: "pilot",
            vision: false,
            defaults: { ...profile, ...profiles.chapter_merge, profiles },
          },
        ],
        scene_spend: [
          {
            code: "PT-010",
            model: "deepseek-flash",
            calls: 3,
            tokens: 900,
            amount: "0.01",
            currency: "CNY",
          },
          {
            code: "PT-010",
            model: "deepseek-v4-pro",
            calls: 1,
            tokens: 300,
            amount: "0.02",
            currency: "CNY",
          },
        ],
        catalog: [],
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
      posted = (await request.json()) as ApiSchemas["ExternalServicePolicyWrite"];
      published = {
        revision: published.revision + 1,
        published_at: "2026-12-26T00:00:00Z",
        state: "published",
        policy: posted.policy,
      };
      return HttpResponse.json(published);
    }),
  );
  const path = "/prompts/" + template.id;
  useLayoutStore.setState({
    viewStates: {
      [path]: {
        values: {
          "prompt-scene-route-PT-010": JSON.stringify({
            ...published.policy,
            routes: {
              "PT-010": {
                ...defaults(),
                adaptive_pages: true,
                split_detail: true,
                auto_apply: false,
              },
            },
          }),
        },
      },
    },
  });
  function defaults() {
    return {
      model: "flash" as const,
      thinking: false,
      max_tokens: 2500,
      timeout_seconds: 90,
      upgrade_chars: 0,
      comparisons: {},
    };
  }
  window.history.replaceState({}, "", path);
  render(<App />);
  await screen.findByRole("textbox", { name: "模板正文" });
  await user.click(screen.getByRole("button", { name: "模型设置" }));
  await screen.findByRole("dialog", { name: "模型设置" });
  expect(await screen.findByText("deepseek-flash")).toBeVisible();
  expect(screen.getByText("deepseek-pro")).toBeVisible();
  expect(screen.getByText("¥0.01")).toBeVisible();
  expect(screen.getByText("¥0.02")).toBeVisible();
  await user.click(screen.getByRole("tab", { name: "概览" }));
  const timeout = screen.getByLabelText("超时（秒）");
  await user.clear(timeout);
  await user.type(timeout, "150");
  const save = screen.getByRole("button", { name: "保存设置" });
  await waitFor(() => expect(save).toBeEnabled());
  await user.click(save);
  await waitFor(() => expect(posted).not.toBeNull());
  const request = posted as unknown as ApiSchemas["ExternalServicePolicyWrite"];
  expect(JSON.stringify(request)).not.toContain("adaptive_pages");
  expect(JSON.stringify(request)).not.toContain("split_detail");
  expect(JSON.stringify(request)).not.toContain("auto_apply");
  expect(request.policy.routes?.["PT-010"]?.profiles?.overview.timeout_seconds).toBe(150);
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "模型设置" })).not.toBeInTheDocument(),
  );
});
