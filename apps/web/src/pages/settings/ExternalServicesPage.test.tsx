import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../../App";
import type { ApiSchemas } from "../../api/client";
import { server } from "../../test/server";

const id = "00000000-0000-4000-8000-000000000091";

it("统一配置密钥，保存后展开服务，A 股来源确认发布", async () => {
  const user = userEvent.setup();
  const initial: ApiSchemas["ExternalServicePolicyVersion"] = {
    revision: 0,
    published_at: null,
    policy: {
      paused: false,
      disabled_provider_ids: [],
      scope: "authorized",
      scope_ids: [],
      daily_limit: null,
      monthly_limit: null,
    },
  };
  let published = initial;
  const versions = [initial];
  let publishedCount = 0;
  let financialRevision = 0;
  const state: ApiSchemas["ExternalServicesState"] = {
    a_share_provider: "hithink",
    scenes: [],
    scene_spend: [],
    catalog: [
      {
        key: "deepseek.asr",
        name: "DeepSeek ASR",
        provider: "deepseek",
        category: "ai",
        capabilities: ["asr"],
        model_ids: [],
        endpoint: "https://api.deepseek.com/v1/tools/asr",
        purpose: "直播与作品音频转写",
        credential_fields: ["API Key"],
        poc: "POC-04",
        qualification: "",
        registration_ids: [id],
        registered_active: true,
        source_selected: null,
      },
      {
        key: "hithink.financial",
        name: "同花顺 Financial-API",
        provider: "hithink",
        category: "financial",
        capabilities: ["financial"],
        model_ids: [],
        endpoint: "https://fuyao.aicubes.cn",
        purpose: "A 股行情",
        credential_fields: ["API Key"],
        poc: "POC-07",
        qualification: "A 股单选来源",
        registration_ids: [],
        registered_active: false,
        source_selected: true,
      },
      {
        key: "tushare.financial",
        name: "Tushare",
        provider: "tushare",
        category: "financial",
        capabilities: ["financial"],
        model_ids: [],
        endpoint: "https://api.tushare.pro",
        purpose: "A 股行情",
        credential_fields: ["Pro Token"],
        poc: "POC-07",
        qualification: "A 股单选来源",
        registration_ids: [],
        registered_active: false,
        source_selected: false,
      },
      {
        key: "longbridge.financial",
        name: "Longbridge（长桥）",
        provider: "longbridge",
        category: "financial",
        capabilities: ["financial"],
        model_ids: [],
        endpoint: "https://openapi.longbridge.com",
        purpose: "港美股只读行情",
        credential_fields: ["App Key", "App Secret", "Access Token"],
        poc: "POC-07",
        qualification: "",
        registration_ids: [],
        registered_active: false,
        source_selected: null,
      },
    ],
    providers: [
      {
        id,
        provider: "deepseek",
        capability: "asr",
        model_id: "deepseek-tools-asr",
        endpoint: "https://api.deepseek.com/v1/tools/asr",
        registered_active: true,
        credential_managed: true,
        pricing: { rate_per_hour: "0.8", price_version: "fixture" },
        created_at: "2026-12-21T00:00:00Z",
      },
    ],
    published,
    budget: {
      currency: "CNY",
      daily_limit: "2.00",
      monthly_limit: "10.00",
      day_spent: "0.00",
      month_spent: "0.00",
      day_reserved: "0.00",
      month_reserved: "0.00",
      revision: 1,
    },
  };
  const runtimeVersion: ApiSchemas["ExternalRuntimeServiceVersion"] = {
    key: "deepseek.asr",
    revision: 1,
    published_at: "2026-12-21T00:00:00Z",
    values: {
      endpoint: "https://api.deepseek.com/v1/tools/asr",
      model_id: "deepseek-tools-asr",
      price_version: "fixture",
      rate_per_hour: "0.8",
      preprocessing: "pcm16-v1",
      input_per_million: null,
      output_per_million: null,
    },
    credential_configured: true,
  };
  let runtimePublished = runtimeVersion;
  server.use(
    http.get("*/api/v1/external-services/financial-credentials", () =>
      HttpResponse.json([
        { provider: "hithink", revision: 1, published_at: "2026-12-21T00:00:00Z" },
        { provider: "tushare", revision: financialRevision, published_at: null },
        { provider: "longbridge", revision: 0, published_at: null },
      ]),
    ),
    http.post("*/api/v1/external-services/financial-credentials", async ({ request }) => {
      expect(await request.json()).toEqual({
        provider: "tushare",
        base_revision: 0,
        fields: { "Pro Token": "fake-test-token" },
      });
      financialRevision++;
      return HttpResponse.json({
        provider: "tushare",
        revision: financialRevision,
        published_at: "2026-12-21T00:00:00Z",
      });
    }),
    http.get("*/api/v1/external-services/deepseek-credential", () =>
      HttpResponse.json({
        published_revision: 1,
        loaded_revision: 1,
        published_at: "2026-12-21T00:00:00Z",
        credential_configured: true,
      }),
    ),
    http.get("*/api/v1/external-services/runtime-config", () =>
      HttpResponse.json([
        {
          key: "deepseek.asr",
          published: runtimePublished,
          loaded_revision: 1,
          versions: [runtimePublished],
        },
      ]),
    ),
    http.post("*/api/v1/external-services/runtime-config/deepseek.asr", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalRuntimeServiceWrite"];
      expect(body.values.rate_per_hour).toBe("1.2");
      runtimePublished = { ...runtimeVersion, revision: 2, values: body.values };
      return HttpResponse.json(runtimePublished);
    }),
    http.get("*/api/v1/external-services", () =>
      HttpResponse.json({
        ...state,
        published,
        a_share_provider: published.policy.a_share_provider ?? state.a_share_provider,
      }),
    ),
    http.get("*/api/v1/external-services/versions", () =>
      HttpResponse.json({ items: [...versions].reverse() }),
    ),
    http.post("*/api/v1/external-services/versions", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalServicePolicyWrite"];
      expect(body.policy).toMatchObject({
        a_share_provider: "tushare",
        disabled_service_keys: [],
        scope: "authorized",
      });
      published = {
        revision: published.revision + 1,
        published_at: "2026-12-21T00:00:00Z",
        policy: body.policy,
      };
      versions.push(published);
      publishedCount++;
      return HttpResponse.json(published);
    }),
  );
  window.history.replaceState({}, "", "/settings/providers");
  render(<App />);
  await screen.findByRole("region", { name: "密钥与服务" });
  const settings = screen.getByRole("navigation", { name: "设置分区" });
  expect(within(settings).getByRole("link", { name: "密钥与服务" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(screen.queryByRole("button", { name: "更多设置" })).toBeNull();
  expect(screen.queryByRole("button", { name: "模型设置" })).toBeNull();
  expect(screen.queryByRole("switch")).toBeNull();
  expect(screen.queryByText("真实费用汇总和逐笔调用记录在")).toBeNull();
  expect(
    within(screen.getByRole("region", { name: "密钥与服务" })).queryByRole("link", {
      name: "调用账单",
    }),
  ).toBeNull();
  expect(screen.queryByRole("combobox", { name: "调用范围" })).toBeNull();
  expect(screen.getByText("DeepSeek ASR")).toBeVisible();
  const details = screen.getAllByText("接口与运行配置")[0];
  if (!details) throw new Error("缺少接口与运行配置");
  await user.click(details);
  expect(screen.getAllByText("https://api.deepseek.com/v1/tools/asr")[0]).toBeVisible();
  const rate = await screen.findByRole("textbox", { name: "每小时价格（元）" });
  await user.clear(rate);
  await user.type(rate, "1.2");
  await user.click(screen.getByRole("button", { name: "发布运行配置" }));
  await user.click(screen.getByRole("button", { name: "确认发布运行配置" }));
  await screen.findByText("V2 已发布，等待后台切换到新配置。");
  expect(screen.getAllByText("同花顺 Financial-API").length).toBeGreaterThan(0);
  expect(screen.getAllByText("免费，不计费").length).toBeGreaterThan(0);
  expect(screen.getByText("配置密钥后可查看接口和运行配置。")).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "Tushare 配置凭据" }));
  await user.type(screen.getByLabelText("Pro Token"), "fake-test-token");
  await user.click(screen.getByRole("button", { name: "保存凭据" }));
  await user.click(screen.getByRole("button", { name: "确认保存" }));
  await user.click(screen.getByRole("radio", { name: "Tushare" }));
  expect(screen.getByText("有未保存的修改")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "保存设置" }));
  expect(within(screen.getByRole("dialog")).getByText(/A 股数据源 · Tushare/)).toBeVisible();
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "确认保存" }));
  await screen.findByText("设置已保存");
  expect(publishedCount).toBe(1);
});

it("配置状态页提示缺项，并说明录制仍可使用", async () => {
  server.use(
    http.get("*/api/v1/external-services", () =>
      HttpResponse.json({
        a_share_provider: "hithink",
        scenes: [],
        scene_spend: [],
        catalog: [],
        providers: [],
        published: {
          revision: 0,
          published_at: null,
          policy: {
            paused: false,
            disabled_provider_ids: [],
            scope: "authorized",
            scope_ids: [],
            daily_limit: null,
            monthly_limit: null,
          },
        },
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
    http.get("*/api/v1/external-services/deepseek-credential", () =>
      HttpResponse.json({
        published_revision: null,
        loaded_revision: null,
        published_at: null,
        credential_configured: false,
      }),
    ),
    http.get("*/api/v1/external-services/financial-credentials", () =>
      HttpResponse.json([
        { provider: "hithink", revision: 0, published_at: null },
        { provider: "tushare", revision: 0, published_at: null },
        { provider: "longbridge", revision: 0, published_at: null },
      ]),
    ),
  );
  window.history.replaceState({}, "", "/settings/status");
  render(<App />);
  expect((await screen.findAllByText("配置未齐")).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/录制和已有内容仍可使用/).length).toBeGreaterThan(0);
  expect(screen.getByText("尚未配置共享密钥")).toBeVisible();
  await waitFor(() =>
    expect(screen.getByTestId("config-readiness-trigger")).toHaveAttribute(
      "href",
      "/settings/status",
    ),
  );
});
