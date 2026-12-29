import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../../App";
import type { ApiSchemas } from "../../api/client";
import { server } from "../../test/server";
import { sessionFixture } from "../../test/fixtures";
import { useLayoutStore } from "../../stores/layoutStore";

const id = "00000000-0000-4000-8000-000000000091";

it("统一配置密钥，保存后展开服务，点击保存设置立即发布", async () => {
  const user = userEvent.setup();
  const initial: ApiSchemas["ExternalServicePolicyVersion"] = {
    revision: 0,
    published_at: null,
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
  let published = initial;
  const versions: ApiSchemas["ExternalServicePolicyVersion"][] = [initial];
  function retirePublished() {
    const index = versions.findIndex((item) => item.revision === published.revision);
    const current = versions[index];
    if (!current) throw new Error("缺少当前已发布策略");
    versions[index] = { ...current, state: "retired" };
  }
  let publishedCount = 0;
  let draftCount = 0;
  let rollbackCount = 0;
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
        purpose: "直播转写与作品音频转写",
        credential_fields: ["API Key"],
        poc: "POC-04",
        qualification: "",
        registration_ids: [id],
        registered_active: true,
        source_selected: null,
      },
      {
        key: "deepseek.flash",
        name: "DeepSeek Flash",
        provider: "deepseek",
        category: "ai",
        capabilities: ["chat"],
        model_ids: ["deepseek-flash"],
        endpoint: "https://api.deepseek.com/chat/completions",
        purpose: "直播与提示词场景的文本分析和校对",
        credential_fields: ["API Key"],
        poc: "POC-04",
        qualification: "",
        registration_ids: ["00000000-0000-4000-8000-000000000092"],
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
      {
        id: "00000000-0000-4000-8000-000000000092",
        provider: "deepseek",
        capability: "chat",
        model_id: "deepseek-flash",
        endpoint: "https://api.deepseek.com/chat/completions",
        registered_active: true,
        credential_managed: true,
        pricing: {
          input_per_million: "2",
          output_per_million: "8",
          price_version: "fixture-flash",
        },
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
      tariff: null,
    },
    credential_configured: true,
  };
  let runtimePublished = runtimeVersion;
  const flashRuntime: ApiSchemas["ExternalRuntimeServiceVersion"] = {
    key: "deepseek.flash",
    revision: 1,
    published_at: "2026-12-21T00:00:00Z",
    values: {
      endpoint: "https://api.deepseek.com/chat/completions",
      model_id: "deepseek-flash",
      price_version: "fixture-flash",
      rate_per_hour: null,
      preprocessing: null,
      input_per_million: "2",
      output_per_million: "8",
      tariff: null,
    },
    credential_configured: true,
  };
  let flashPublished = flashRuntime;
  let flashPublishedCount = 0;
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
        {
          key: "deepseek.flash",
          published: flashPublished,
          loaded_revision: 1,
          versions: [flashPublished],
        },
      ]),
    ),
    http.post("*/api/v1/external-services/runtime-config/deepseek.asr", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalRuntimeServiceWrite"];
      expect(body.values.rate_per_hour).toBe("1.2");
      runtimePublished = { ...runtimeVersion, revision: 2, values: body.values };
      return HttpResponse.json(runtimePublished);
    }),
    http.post("*/api/v1/external-services/runtime-config/deepseek.flash", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalRuntimeServiceWrite"];
      expect(body.values.input_per_million).toBe("2");
      expect(body.values.output_per_million).toBe("8");
      expect(body.values.tariff).toMatchObject({
        effective_from: "2026-12-01T00:00:00+08:00",
        public_holidays: ["2026-10-01"],
        peak: {
          cache_hit_input_per_million: "0.04",
          cache_miss_input_per_million: "2",
          output_per_million: "8",
        },
        off_peak: {
          cache_hit_input_per_million: "0.02",
          cache_miss_input_per_million: "1",
          output_per_million: "4",
        },
      });
      flashPublishedCount++;
      flashPublished = { ...flashRuntime, revision: 2, values: body.values };
      return HttpResponse.json(flashPublished);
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
    http.post("*/api/v1/external-services/drafts", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalServicePolicyWrite"];
      expect(body.base_revision).toBe(published.revision);
      expect(body.policy).toMatchObject({
        a_share_provider: "tushare",
        disabled_service_keys: [],
        scope: "authorized",
      });
      draftCount++;
      const draft: ApiSchemas["ExternalServicePolicyVersion"] = {
        revision: 1,
        published_at: null,
        state: "draft",
        created_at: "2026-12-21T00:00:00Z",
        base_revision: published.revision,
        policy: body.policy,
      };
      versions.push(draft);
      return HttpResponse.json(draft);
    }),
    http.post("*/api/v1/external-services/drafts/:revision/publish", ({ params }) => {
      const draft = versions.find((item) => item.revision === Number(params.revision));
      if (!draft || draft.state !== "draft") return new HttpResponse(null, { status: 409 });
      retirePublished();
      published = {
        ...draft,
        state: "published",
        published_at: "2026-12-21T00:00:00Z",
      };
      const index = versions.findIndex((item) => item.revision === draft.revision);
      versions[index] = published;
      publishedCount++;
      return HttpResponse.json(published);
    }),
    http.post(
      "*/api/v1/external-services/versions/:revision/rollback",
      async ({ request, params }) => {
        const target = versions.find((item) => item.revision === Number(params.revision));
        const body = (await request.json()) as ApiSchemas["ExternalServicePolicyRollbackWrite"];
        expect(target?.state).toBe("retired");
        expect(body.expected_published_revision).toBe(published.revision);
        expect(body.reason).toBe("恢复历史策略");
        if (!target) return new HttpResponse(null, { status: 404 });
        retirePublished();
        published = {
          ...target,
          revision: Math.max(...versions.map((item) => item.revision)) + 1,
          state: "published",
          published_at: "2026-12-22T00:00:00Z",
          created_at: "2026-12-22T00:00:00Z",
        };
        versions.push(published);
        rollbackCount++;
        return HttpResponse.json(published);
      },
    ),
  );
  window.history.replaceState({}, "", "/settings/providers");
  render(<App />);
  await screen.findByRole("region", { name: "服务与密钥" }, { timeout: 5000 });
  const settings = screen.getByRole("navigation", { name: "设置分区" });
  expect(within(settings).getByRole("link", { name: "服务与密钥" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(screen.queryByRole("button", { name: "更多设置" })).toBeNull();
  expect(screen.queryByRole("button", { name: "模型设置" })).toBeNull();
  expect(screen.queryByRole("switch")).toBeNull();
  expect(screen.queryByText("真实费用汇总和逐笔调用记录在")).toBeNull();
  expect(
    within(screen.getByRole("region", { name: "服务与密钥" })).queryByRole("link", {
      name: "用量与费用",
    }),
  ).toBeNull();
  expect(screen.queryByRole("combobox", { name: "调用范围" })).toBeNull();
  expect(screen.queryByRole("button", { name: "保存设置" })).toBeNull();
  await user.click(screen.getByText(/接口与计费 · /));
  expect(screen.getByText("DeepSeek ASR")).toBeVisible();
  const details = screen.getAllByText("接口与计费详情")[0];
  if (!details) throw new Error("缺少接口与计费详情");
  await user.click(details);
  expect(screen.getAllByText("https://api.deepseek.com/v1/tools/asr")[0]).toBeVisible();
  expect(screen.queryByLabelText("每小时价格（元）")).toBeNull();
  expect(screen.queryByRole("link", { name: "编辑运行参数" })).toBeNull();
  const trigger = await screen.findByRole("button", { name: "DeepSeek ASR 编辑参数" });
  expect(window.location.pathname).toBe("/settings/providers");
  await user.click(trigger);
  const rate = await screen.findByRole("textbox", { name: "每小时价格（元）" });
  await user.clear(rate);
  await user.type(rate, "1.2");
  expect(screen.getByText("每小时价格（元） · 0.8 → 1.2")).toBeVisible();
  const overlay = document.querySelector<HTMLElement>(".fi-dialog-overlay");
  if (!overlay) throw new Error("未找到抽屉蒙层");
  await user.click(overlay);
  await waitFor(() => expect(trigger).toHaveFocus());
  await user.click(trigger);
  expect(await screen.findByLabelText("每小时价格（元）")).toHaveValue("1.2");
  const asrHistory = screen.getAllByRole("combobox", { name: "历史运行配置" })[0];
  if (!asrHistory) throw new Error("缺少运行历史");
  await user.selectOptions(asrHistory, "1");
  expect(screen.getByText(/载入 V1 会覆盖未发布的参数/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "保留修改" }));
  expect(screen.getByLabelText("每小时价格（元）")).toHaveValue("1.2");
  expect(screen.getByText("有未发布参数")).toBeVisible();
  const asrPublish = screen.getAllByRole("button", { name: "发布运行配置" })[0];
  if (!asrPublish) throw new Error("缺少 ASR 发布按钮");
  await user.click(asrPublish);
  const asrConfirm = screen.getAllByRole("button", { name: "确认发布运行配置" })[0];
  if (!asrConfirm) throw new Error("缺少 ASR 发布确认");
  await user.click(asrConfirm);
  await screen.findByText("V2 已发布，等待后台切换到新配置。");
  expect(screen.queryByText("有未发布参数")).toBeNull();
  expect(screen.getByText("仍在使用 V1 · 新版本待生效")).toBeVisible();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
  await user.click(screen.getByRole("button", { name: "DeepSeek Flash 编辑参数" }));
  await user.click(await screen.findByRole("button", { name: "配置分时价目" }));
  fireEvent.change(screen.getByLabelText("生效时间（北京时间）"), {
    target: { value: "2026-12-01T00:00" },
  });
  await user.type(screen.getByLabelText("高峰缓存命中输入价（元）"), "0.04");
  await user.type(screen.getByLabelText("空闲缓存命中输入价（元）"), "0.02");
  await user.type(screen.getByLabelText("空闲缓存未命中输入价（元）"), "1");
  await user.type(screen.getByLabelText("空闲输出价（元）"), "4");
  await user.type(screen.getByLabelText("法定节假日（北京时间，逗号分隔）"), "2026-10-01");
  const flashPublish = screen.getAllByRole("button", { name: "发布运行配置" }).at(-1);
  if (!flashPublish) throw new Error("缺少 Flash 发布按钮");
  await user.click(flashPublish);
  const publishButtons = screen.getAllByRole("button", { name: "确认发布运行配置" });
  const flashConfirm = publishButtons.at(-1);
  if (!flashConfirm) throw new Error("缺少 Flash 发布确认");
  await user.click(flashConfirm);
  await waitFor(() => expect(flashPublishedCount).toBe(1));
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "确认发布运行配置" })).toBeNull(),
  );
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "切换来源" }));
  await screen.findByRole("radio", { name: "Tushare" });
  expect(screen.getAllByText("同花顺 Financial-API").length).toBeGreaterThan(0);
  expect(screen.getAllByText("免费，不计费").length).toBeGreaterThan(0);
  expect(screen.getByText("港美股只读 · 不计费")).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "Tushare 管理密钥" }));
  await user.type(screen.getByLabelText("Pro Token"), "fake-test-token");
  await user.click(screen.getByRole("button", { name: "保存凭据" }));
  await user.click(screen.getByRole("button", { name: "确认保存" }));
  await user.click(screen.getByRole("radio", { name: "Tushare" }));
  expect(screen.getByText("未保存修改")).toBeVisible();
  expect(screen.getByText("已修改 A 股来源。保存并发布后用于新请求。")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "保存设置" }));
  await screen.findByText("设置已保存并发布为 V1，已有调用记录保留。");
  await user.click(screen.getByRole("button", { name: "切换来源" }));
  expect(draftCount).toBe(1);
  expect(publishedCount).toBe(1);
  expect(screen.queryByRole("dialog", { name: /发布设置/ })).not.toBeInTheDocument();
  expect(published.policy).toMatchObject({ a_share_provider: "tushare" });
  expect(
    await screen.findByRole("button", { name: "打开版本历史，当前为已发布 V1" }),
  ).toBeVisible();
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  const history = screen.getByRole("dialog", { name: "版本历史" });
  await user.click(
    await within(history).findByRole("button", {
      name: "历史版本 V0",
    }),
  );
  expect(
    await screen.findByRole("button", { name: "打开版本历史，当前为历史版本 V0" }),
  ).toBeVisible();
  expect(screen.getByText("当前为历史版本 V0。")).toBeVisible();
  await waitFor(() => expect(screen.getByRole("button", { name: /打开版本历史/ })).toHaveFocus());
  expect(screen.getByRole("radio", { name: "同花顺 Financial-API" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "回滚至此版本" }));
  const rollbackDialog = await screen.findByRole("dialog", { name: "确认回滚历史版本" });
  await user.type(
    within(rollbackDialog).getByRole("textbox", { name: "人工确认说明" }),
    "恢复历史策略",
  );
  await user.click(within(rollbackDialog).getByRole("button", { name: "确认回滚" }));
  await waitFor(() => expect(rollbackCount).toBe(1));
  expect(
    await screen.findByRole("button", { name: "打开版本历史，当前为已发布 V2" }),
  ).toBeVisible();
  expect(
    await screen.findByText("已按 V0 回滚并发布为 V2，凭据和历史账单保持不变。"),
  ).toBeVisible();
});

function renderPolicyDrafts({ count = 1, failFirst = false } = {}) {
  const published: ApiSchemas["ExternalServicePolicyVersion"] = {
    revision: 1,
    published_at: "2026-12-21T00:00:00Z",
    state: "published",
    created_at: "2026-12-21T00:00:00Z",
    base_revision: 0,
    policy: {
      paused: false,
      disabled_provider_ids: [],
      scope: "authorized",
      scope_ids: [],
      daily_limit: null,
      monthly_limit: null,
      a_share_provider: "hithink",
    },
  };
  const drafts = Array.from(
    { length: count },
    (_, index): ApiSchemas["ExternalServicePolicyVersion"] => ({
      ...published,
      revision: count + 1 - index,
      state: "draft",
      published_at: null,
      base_revision: 1,
      policy: { ...published.policy, a_share_provider: "tushare" },
    }),
  );
  const keys: string[] = [];
  server.use(
    http.get("*/api/v1/external-services", () =>
      HttpResponse.json({
        a_share_provider: "hithink",
        scenes: [],
        scene_spend: [],
        catalog: [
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
        providers: [],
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
      }),
    ),
    http.get("*/api/v1/external-services/financial-credentials", () =>
      HttpResponse.json([
        { provider: "hithink", revision: 1, published_at: "2026-12-21T00:00:00Z" },
        { provider: "tushare", revision: 0, published_at: null },
        { provider: "longbridge", revision: 0, published_at: null },
      ]),
    ),
    http.get("*/api/v1/external-services/deepseek-credential", () =>
      HttpResponse.json({
        published_revision: null,
        loaded_revision: null,
        published_at: null,
        credential_configured: false,
      }),
    ),
    http.get("*/api/v1/external-services/versions", () =>
      HttpResponse.json({ items: [...drafts, published] }),
    ),
    http.post("*/api/v1/external-services/drafts/:revision/discard", ({ params, request }) => {
      const draft = drafts.find((item) => item.revision === Number(params.revision));
      if (draft?.state !== "draft") return new HttpResponse(null, { status: 409 });
      keys.push(request.headers.get("Idempotency-Key") ?? "");
      if (failFirst && keys.length === 1)
        return HttpResponse.json({ detail: "暂时无法丢弃" }, { status: 503 });
      draft.state = "discarded";
      return HttpResponse.json({ ok: true });
    }),
  );
  window.history.replaceState({}, "", "/settings/providers");
  render(<App />);
  return keys;
}

it("保存草稿后可丢弃，已丢弃列表只读查看来源", async () => {
  const user = userEvent.setup();
  const keys = renderPolicyDrafts();
  await user.click(await screen.findByRole("button", { name: "切换来源" }));
  expect(await screen.findByText("已发布 V1")).toBeVisible();
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  const history = screen.getByRole("dialog", { name: "版本历史" });
  await user.click(await within(history).findByRole("button", { name: "草稿 V2" }));
  expect(await screen.findByRole("button", { name: "打开版本历史，当前为草稿 V2" })).toBeVisible();
  expect(screen.getByRole("radio", { name: "Tushare" })).toBeChecked();
  await user.click(screen.getByRole("radio", { name: "同花顺 Financial-API" }));
  expect(screen.getByRole("button", { name: "丢弃草稿" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  expect(await screen.findByRole("button", { name: "丢弃 V2 草稿" })).toBeDisabled();
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("radio", { name: "Tushare" }));
  await user.click(screen.getByRole("button", { name: "丢弃草稿" }));
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "取消" }));
  expect(keys).toHaveLength(0);
  await user.click(screen.getByRole("button", { name: "丢弃草稿" }));
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "确认丢弃" }));
  await screen.findByText("已丢弃草稿 V2");
  expect(screen.getByRole("radio", { name: "同花顺 Financial-API" })).toBeChecked();
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  const sheet = screen.getByRole("dialog", { name: "版本历史" });
  expect(within(sheet).queryByRole("button", { name: "草稿 V2" })).not.toBeInTheDocument();
  await user.click(within(sheet).getByRole("button", { name: "已丢弃" }));
  await user.click(within(sheet).getByText("已丢弃 V2"));
  expect(await within(sheet).findByText("A 股数据源 · Tushare")).toBeVisible();
});

it("调用策略逐份丢弃保留抽屉、页码和非目标版本，重试复用原确认", async () => {
  const user = userEvent.setup();
  const keys = renderPolicyDrafts({ count: 18, failFirst: true });
  await user.click(await screen.findByRole("button", { name: "切换来源" }));
  const open = () => screen.findByRole("button", { name: /打开版本历史/ });
  await user.click(await open());
  await user.click(await screen.findByRole("button", { name: "下一页" }));
  await user.click(await screen.findByRole("button", { name: "草稿 V2" }));
  expect(await open()).toHaveAccessibleName("打开版本历史，当前为草稿 V2");
  await user.click(await open());
  const sheet = screen.getByRole("dialog", { name: "版本历史" });
  const history = within(sheet);
  const body = sheet.querySelector('[data-dialog-section="body"]');
  if (!body) throw new Error("缺少调用策略版本历史滚动区");
  body.scrollTop = 96;
  for (const [revision, effect, selected] of [
    [3, "丢弃后仍保留当前查看的版本。", "草稿 V2"],
    [2, "丢弃后将切回当前发布设置。", "已发布 V1"],
  ] as const) {
    const name = `丢弃 V${revision} 草稿`;
    await user.click(await history.findByRole("button", { name }));
    const confirmation = screen.getByRole("dialog", { name: `丢弃草稿 V${revision}？` });
    expect(confirmation).toHaveTextContent(effect);
    const confirm = within(confirmation).getByRole("button", { name: "确认丢弃" });
    await user.click(confirm);
    if (revision === 3) {
      expect(await within(confirmation).findByText("暂时无法丢弃")).toBeVisible();
      await user.click(confirm);
    }
    await waitFor(() => expect(confirmation).not.toBeInTheDocument());
    expect(await history.findByRole("status")).toHaveTextContent(`已丢弃草稿 V${revision}`);
    await waitFor(() => expect(history.queryByRole("button", { name })).toBeNull());
    expect(history.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 2 / 2 页");
    const next = history.getByRole("button", { name: selected });
    expect(next).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(next).toHaveFocus());
    expect(body).toBeInTheDocument();
    expect(body.scrollTop).toBe(96);
  }
  expect(keys).toHaveLength(3);
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  expect(keys[2]).not.toBe(keys[1]);
  await user.keyboard("{Escape}");
  expect(await open()).toHaveAccessibleName("打开版本历史，当前为已发布 V1");
  expect(screen.getByRole("radio", { name: "同花顺 Financial-API" })).toBeChecked();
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
          state: "published",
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
  expect(await screen.findByText("尚未配置共享密钥", {}, { timeout: 5000 })).toBeVisible();
  expect((await screen.findAllByText("配置未齐")).length).toBeGreaterThan(0);
  expect(screen.queryByRole("button", { name: /同花顺.*管理密钥/ })).toBeNull();
  expect(screen.getByText(/目录或凭据状态不完整，请重新核对/)).toBeVisible();
  expect(screen.getAllByText(/录制和已有内容仍可使用/).length).toBeGreaterThan(0);
  expect(screen.queryByRole("button", { name: /管理密钥/ })).toBeNull();
  expect(screen.queryByRole("region", { name: "常用配置" })).toBeNull();
  expect(screen.getByRole("link", { name: "查看服务" })).toHaveAttribute(
    "href",
    "/settings/providers?service=deepseek",
  );
  expect(screen.queryByRole("link", { name: /管理密钥/ })).toBeNull();
  await waitFor(() =>
    expect(screen.getByTestId("config-readiness-trigger")).toHaveAttribute(
      "href",
      "/settings/status",
    ),
  );
});

it.each(["discarded", "denied", "updated"])(
  "调用策略恢复草稿时核验历史，避免回显旧选择（%s）",
  async (mode) => {
    const user = userEvent.setup();
    renderPolicyDrafts();
    await user.click(await screen.findByRole("button", { name: "切换来源" }));
    await user.click(await screen.findByRole("button", { name: /打开版本历史/ }));
    await user.click(await screen.findByRole("button", { name: "草稿 V2" }));
    expect(await screen.findByRole("radio", { name: "Tushare" })).toBeChecked();
    cleanup();
    server.use(
      http.get("*/api/v1/external-services/versions", () =>
        mode === "denied"
          ? HttpResponse.json({ title: "无权访问" }, { status: 403 })
          : HttpResponse.json({
              items: [
                {
                  revision: 2,
                  base_revision: 1,
                  state: mode === "discarded" ? "discarded" : "draft",
                  policy: { a_share_provider: "hithink" },
                },
              ],
            }),
      ),
    );
    render(<App />);
    if (mode !== "updated")
      await user.click(await screen.findByRole("button", { name: "返回当前设置" }));
    expect(await screen.findByRole("radio", { name: "同花顺 Financial-API" })).toBeChecked();
    if (mode !== "updated") expect(screen.queryByRole("button", { name: "保存设置" })).toBeNull();
  },
);

it("点蒙层关闭密钥抽屉，焦点回到按钮，重开不保留未提交的密钥", async () => {
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/settings/providers");
  render(<App />);
  const target = await screen.findByRole("button", { name: "DeepSeek 管理密钥" });
  await user.click(target);
  await user.type(await screen.findByLabelText("DeepSeek API Key"), "only-fixture");
  const overlay = document.querySelector<HTMLElement>(".fi-dialog-overlay");
  if (!overlay) throw new Error("未找到抽屉蒙层");
  await user.click(overlay);
  await waitFor(() => expect(target).toHaveFocus());
  expect(screen.queryByRole("dialog")).toBeNull();
  await user.click(target);
  expect(await screen.findByLabelText("DeepSeek API Key")).toHaveValue("");
});

it("配置状态直达密钥并还焦，轮换时会话变化则清空输入且不写入", async () => {
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/settings/status");
  render(<App />);
  await user.click(await screen.findByRole("link", { name: "查看服务" }));
  const target = await screen.findByRole("button", { name: "DeepSeek 管理密钥" });
  await waitFor(() => expect(target).toHaveFocus());
  await user.click(target);
  const dialog = within(await screen.findByRole("dialog", { name: "设置 DeepSeek 密钥" }));
  const input = dialog.getByLabelText("DeepSeek API Key");
  expect(input).toHaveAttribute("type", "password");
  expect(input).toHaveValue("");
  const dummy = "fixture-only-change-session";
  await user.type(input, dummy);
  await user.click(dialog.getByRole("button", { name: "保存密钥" }));
  expect(JSON.stringify(useLayoutStore.getState().viewStates)).not.toContain(dummy);
  let writes = 0;
  server.use(
    http.get(
      "*/api/v1/session",
      () => HttpResponse.json({ ...sessionFixture, csrf_token: "changed-session" }),
      { once: true },
    ),
    http.post("*/api/v1/external-services/deepseek-credential", () => {
      writes++;
      return new HttpResponse(null, { status: 409 });
    }),
  );
  await user.click(dialog.getByRole("button", { name: "确认保存密钥" }));
  expect(await dialog.findByRole("alert")).toHaveTextContent("未提交凭据");
  expect(input).toHaveValue("");
  expect(writes).toBe(0);
  await user.keyboard("{Escape}");
  await waitFor(() => expect(target).toHaveFocus());
  expect(window.location.pathname + window.location.search).toBe(
    "/settings/providers?service=deepseek",
  );
  await user.click(screen.getByRole("link", { name: "返回系统概况" }));
  expect(window.location.pathname).toBe("/settings/status");
  expect(JSON.stringify(useLayoutStore.getState())).not.toContain(dummy);
});

it("旧概况定位仍指向对应按钮，返回后保留焦点且不自动进入密钥表单", async () => {
  window.history.replaceState(
    { usr: { from: "config-status" } },
    "",
    "/settings/providers?service=deepseek",
  );
  render(<App />);
  const target = await screen.findByRole("button", { name: "DeepSeek 管理密钥" });
  await waitFor(() => expect(target).toHaveFocus());
  expect(screen.queryByRole("dialog")).toBeNull();
  await userEvent.click(screen.getByRole("link", { name: "返回系统概况" }));
  const row = await screen.findByRole("link", { name: "查看服务" });
  await waitFor(() => expect(row).toHaveFocus());
  expect(window.location.pathname).toBe("/settings/status");
});

it("拒绝带重复参数的服务定位，绝不自动打开凭据输入", async () => {
  window.history.replaceState({}, "", "/settings/providers?service=deepseek&service=tushare");
  render(<App />);
  expect(await screen.findByText(/无法定位该服务/)).toBeVisible();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByLabelText("DeepSeek API Key")).toBeNull();
});

it("本机健康状态异常时页面和底栏同时撤下结论，复查通过再恢复", async () => {
  let failed = true;
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        status: failed ? "degraded" : "ok",
        components: [],
        at: "2026-12-21T00:00:00Z",
      }),
    ),
  );
  window.history.replaceState({}, "", "/settings/status");
  render(<App />);
  expect(await screen.findByText(/未取得有效的本机服务或巡检结果/)).toBeVisible();
  expect(screen.getByTestId("config-readiness-trigger")).toHaveAccessibleName("等待服务");
  expect(screen.queryByText("尚未配置共享密钥")).toBeNull();
  failed = false;
  await userEvent.click(screen.getByRole("button", { name: "重新检查" }));
  expect(await screen.findByText("尚未配置共享密钥")).toBeVisible();
  expect(screen.getByTestId("config-readiness-trigger")).toHaveAccessibleName("配置未齐");
});
