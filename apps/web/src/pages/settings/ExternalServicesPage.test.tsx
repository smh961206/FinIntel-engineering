import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../../App";
import type { ApiSchemas } from "../../api/client";
import { server } from "../../test/server";

const id = "00000000-0000-4000-8000-000000000091";
const session = "00000000-0000-4000-8000-000000000092";

it("系统设置统一导航，外部服务策略限制调用且确认发布，支持历史载入及费用记录", async () => {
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
    scene_spend: [
      {
        code: "PT-025",
        model: "deepseek-flash",
        tokens: 500,
        calls: 2,
        amount: "0.001",
        currency: "CNY",
      },
    ],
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
        key: "deepseek.search",
        name: "DeepSeek Search",
        provider: "deepseek",
        category: "ai",
        capabilities: ["search"],
        model_ids: [],
        endpoint: "https://api.deepseek.com/v1/tools/search",
        purpose: "联网检索",
        credential_fields: ["API Key"],
        poc: "POC-07",
        qualification: "",
        registration_ids: [],
        registered_active: false,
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
    recent_usage: [
      {
        reservation_id: "00000000-0000-4000-8000-000000000093",
        provider: "deepseek",
        model_id: "deepseek-tools-asr",
        task_kind: "live_segment.asr",
        creator_name: "测试博主",
        state: "settled",
        estimated_amount: "0.01",
        actual_amount: "0.0067",
        currency: "CNY",
        created_at: "2026-12-21T00:00:00Z",
      },
    ],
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
  let sharedState = {
    published_revision: 1,
    loaded_revision: 1,
    published_at: "2026-12-21T00:00:00Z",
    credential_configured: true,
  };
  server.use(
    http.get("*/api/v1/external-services/financial-credentials", () =>
      HttpResponse.json([
        { provider: "hithink", revision: 0, published_at: null },
        { provider: "tushare", revision: financialRevision, published_at: null },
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
      HttpResponse.json(sharedState),
    ),
    http.post("*/api/v1/external-services/deepseek-credential", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalSharedCredentialWrite"];
      expect(body.base_revision).toBe(1);
      expect(body.api_key).toBe("fixture-replacement");
      sharedState = { ...sharedState, published_revision: 2 };
      return HttpResponse.json(sharedState);
    }),
    http.get("*/api/v1/external-services/runtime-config", () =>
      HttpResponse.json([
        {
          key: "deepseek.asr",
          published: runtimePublished,
          loaded_revision: 1,
          versions:
            runtimePublished.revision === 1 ? [runtimeVersion] : [runtimePublished, runtimeVersion],
        },
      ]),
    ),
    http.post("*/api/v1/external-services/runtime-config/deepseek.asr", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalRuntimeServiceWrite"];
      expect(body.base_revision).toBe(1);
      expect(body.values.rate_per_hour).toBe("1.2");
      expect(body).not.toHaveProperty("api_key");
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
    http.get("*/api/v1/live-sessions", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.post("*/api/v1/external-services/versions", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalServicePolicyWrite"];
      expect(body.base_revision).toBe(published.revision);
      expect(request.headers.get("Idempotency-Key")).toBeTruthy();
      expect(body.policy).toMatchObject({
        routes: { "PT-025": { model: "pro", thinking: true, timeout_seconds: 35 } },
        disabled_provider_ids: [],
        a_share_provider: "tushare",
        disabled_service_keys: ["deepseek.asr"],
        daily_limit: "0.5",
        monthly_limit: "1.5",
        scope: "sessions",
        scope_ids: [session],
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
  window.history.replaceState({}, "", "/settings/appearance");
  render(<App />);
  await screen.findByRole("heading", { name: "外部服务管理" });
  const settings = screen.getByRole("navigation", { name: "设置分区" });
  expect(within(settings).getByRole("link", { name: "外部服务" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(window.location.pathname).toBe("/settings/providers");
  const guide = screen.getByText("直播逐字稿要怎么设置？");
  await user.click(guide);
  expect(screen.getByText(/已发布的校对设置使用 Flash/)).toBeVisible();
  await user.click(guide);
  expect(screen.getByText("DeepSeek Search")).toBeVisible();
  expect(screen.getByText("当前 A 股来源")).toBeVisible();
  expect(screen.queryByRole("group", { name: "外部服务管理分区" })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "常用设置" })).toBeVisible();
  const advancedToggle = screen.getByRole("button", { name: "高级设置" });
  expect(advancedToggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("button", { name: "版本历史" })).toBeNull();
  await user.click(advancedToggle);
  expect(advancedToggle).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("combobox", { name: "选择外部服务" })).toHaveValue("deepseek.asr");
  await user.click(screen.getByRole("button", { name: "查看配置" }));
  const technical = screen.getByText(/技术信息 · 接口地址/);
  expect(technical.closest("details")).not.toHaveAttribute("open");
  await user.click(technical);
  expect(screen.getAllByText("https://api.deepseek.com/v1/tools/asr")[0]).toBeVisible();
  const rate = await screen.findByRole("textbox", { name: "每小时价格（元）" });
  await user.clear(rate);
  expect(screen.getByRole("button", { name: "发布运行配置" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "重置参数" }));
  expect(rate).toHaveValue("0.8");
  await user.clear(rate);
  await user.type(rate, "1.2");
  expect(screen.queryByLabelText("更换 API Key")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "发布运行配置" }));
  await user.click(screen.getByRole("button", { name: "确认发布运行配置" }));
  await screen.findByText("V2 已发布，等待后台切换到新配置。");
  expect(await screen.findByText("仍在使用 V1 · 新版本待生效")).toBeVisible();
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "关闭" }));
  await user.click(advancedToggle);
  await user.click(await screen.findByRole("button", { name: "更换共享密钥" }));
  const secret = screen.getByLabelText("DeepSeek API Key");
  expect(secret).toHaveValue("");
  await user.type(secret, "fixture-replacement");
  await user.click(screen.getByRole("button", { name: "发布共享密钥" }));
  await user.click(screen.getByRole("button", { name: "确认发布共享密钥" }));
  await screen.findByText("新密钥待生效");
  expect(screen.queryByLabelText("DeepSeek API Key")).not.toBeInTheDocument();
  const first = screen.getByRole("radio", { name: /同花顺/ });
  const second = screen.getByRole("radio", { name: "Tushare" });
  expect(first).toBeChecked();
  expect(second).not.toBeChecked();
  expect(screen.queryByRole("switch", { name: /同花顺|Tushare/ })).toBeNull();
  expect(screen.getByRole("heading", { name: "DeepSeek 服务" })).toBeVisible();
  const panelTitle = screen.getByRole("heading", { name: "财经数据服务" });
  expect(panelTitle).toBeVisible();
  expect(panelTitle.querySelector('svg[aria-hidden="true"]')).toHaveClass("text-accent");
  await user.click(await screen.findByRole("button", { name: "Tushare 配置凭据" }));
  const token = screen.getByLabelText("Pro Token");
  expect(token).toHaveAttribute("type", "password");
  await user.type(token, "fake-test-token");
  await user.click(screen.getByRole("button", { name: "保存凭据" }));
  await user.click(screen.getByRole("button", { name: "确认保存" }));
  await user.click(await screen.findByRole("button", { name: "Tushare 更换凭据" }));
  expect(screen.getByLabelText("Pro Token")).toHaveValue("");
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "取消" }));
  expect(first).toBeChecked();
  expect(screen.queryByText("未发布草稿")).toBeNull();
  await user.click(second);
  expect(screen.getByText("未发布草稿")).toBeVisible();
  await user.click(first);
  expect(screen.queryByText("未发布草稿")).toBeNull();
  await user.click(screen.getByRole("button", { name: "模型分配" }));
  expect(
    screen.getByLabelText("搜索模型场景").closest('[data-dialog-section="header"]'),
  ).toBeVisible();
  await user.selectOptions(screen.getByLabelText("场景筛选"), "planned");
  expect(screen.getByText("没有匹配的场景")).toBeVisible();
  await user.selectOptions(screen.getByLabelText("场景筛选"), "pilot");
  await user.type(screen.getByLabelText("搜索模型场景"), "不存在");
  await user.click(screen.getByRole("button", { name: "清空搜索模型场景" }));
  expect(screen.getByLabelText("搜索模型场景")).toHaveFocus();
  expect(screen.getByText(/500 Token/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: /实时校对/ }));
  expect(screen.queryByText("人工对照评测")).toBeNull();
  expect(screen.queryByRole("spinbutton", { name: /超时/ })).toBeNull();
  await user.selectOptions(screen.getByLabelText("默认模型"), "pro");
  await user.selectOptions(screen.getByLabelText("深度思考"), "true");
  await user.click(screen.getByRole("button", { name: "完成编辑" }));
  await user.click(advancedToggle);
  await user.click(screen.getByRole("button", { name: "模型参数" }));
  await user.click(screen.getByRole("button", { name: /实时校对/ }));
  expect(screen.getByText(/当前选择 Pro/)).toBeVisible();
  expect(screen.getByText("人工对照评测")).toBeVisible();
  const timeout = screen.getByRole("spinbutton", { name: /超时/ });
  await user.clear(timeout);
  await user.click(screen.getByRole("button", { name: "完成编辑" }));
  await user.click(advancedToggle);
  expect(screen.getByText(/请展开高级设置/)).toBeVisible();
  expect(screen.getByRole("button", { name: "发布策略" })).toBeDisabled();
  await user.click(advancedToggle);
  await user.click(screen.getByRole("button", { name: "模型参数" }));
  await user.click(screen.getByRole("button", { name: /实时校对/ }));
  const restoredTimeout = screen.getByRole("spinbutton", { name: /超时/ });
  expect(restoredTimeout).toHaveValue(null);
  await user.type(restoredTimeout, "35");
  await user.click(screen.getByRole("button", { name: "完成编辑" }));
  await user.click(advancedToggle);
  expect(screen.getByText("未发布草稿")).toBeVisible();
  await user.click(second);
  expect(second).toBeChecked();
  expect(first).not.toBeChecked();
  expect(screen.getByText("待发布")).toBeVisible();
  const toggle = screen.getByRole("switch", { name: "DeepSeek ASR 允许调用" });
  expect(toggle).toHaveAttribute("aria-checked", "true");
  await user.click(toggle);
  expect(toggle).toHaveAttribute("aria-checked", "false");
  await user.click(screen.getByRole("button", { name: "调用策略与预算" }));
  await user.type(screen.getByRole("textbox", { name: /每日花费上限/ }), "0.5");
  const monthly = screen.getByRole("textbox", { name: /每月花费上限/ });
  await user.type(monthly, "0.4");
  expect(screen.getByText("每日花费上限不能超过每月花费上限。")).toBeVisible();
  await user.clear(monthly);
  await user.type(monthly, "1.5");
  await user.selectOptions(screen.getByRole("combobox", { name: "调用范围" }), "sessions");
  expect(screen.getByText(/按当前设置发布后/)).toBeVisible();
  await user.type(screen.getByRole("textbox", { name: "范围完整编号" }), session);
  await user.click(screen.getByRole("button", { name: "添加" }));
  expect(screen.queryByText(/按当前设置发布后/)).toBeNull();
  expect(publishedCount).toBe(0);
  await user.click(screen.getByRole("button", { name: "完成编辑" }));
  await user.click(screen.getByRole("button", { name: "发布策略" }));
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "确认发布" }));
  await screen.findByText("V1 已发布");
  expect(second).toBeChecked();
  expect(screen.queryByText("待发布")).toBeNull();
  expect(publishedCount).toBe(1);
  await user.click(screen.getByRole("button", { name: "调用记录" }));
  await user.selectOptions(screen.getByLabelText("结算状态"), "unknown");
  expect(screen.getByText("没有匹配的调用记录")).toBeVisible();
  await user.selectOptions(screen.getByLabelText("结算状态"), "settled");
  await user.type(screen.getByLabelText("搜索调用记录"), "测试博主");
  expect(screen.getByText("0.0067 CNY", { exact: false })).toBeVisible();
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "关闭" }));
  await user.click(advancedToggle);
  await user.click(screen.getByRole("button", { name: "版本历史" }));
  const dialog = screen.getByRole("dialog");
  await within(dialog).findByText("V0");
  const initialVersion = within(dialog).getAllByRole("button", { name: "载入为新草稿" })[1];
  if (!initialVersion) throw new Error("缺少初始策略版本");
  await user.click(initialVersion);
  await waitFor(() => expect(screen.getByText("未发布草稿")).toBeVisible());
  expect(publishedCount).toBe(1);
});
