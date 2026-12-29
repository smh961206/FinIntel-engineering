import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, it, vi } from "vitest";

import type { ApiSchemas } from "../../api/client";
import type { ExternalServicesState, ServicePolicy } from "../../api/externalServices";
import { invalidRoute, MAX_ROUTE_OUTPUT_TOKENS } from "./sceneValidation";
import { SceneRouteEditor } from "./SceneRoutes";

const defaults: ApiSchemas["SceneRoute"] = {
  model: "pro",
  thinking: true,
  max_tokens: 2500,
  timeout_seconds: 90,
  upgrade_chars: 0,
  comparisons: {},
};

function scene(
  code = "PT-010",
  integration: ApiSchemas["ModelScene"]["integration"] = "pilot",
): ApiSchemas["ModelScene"] {
  return {
    code,
    name: code === "PT-010" ? "下播整场总结" : "深度研究",
    integration,
    vision: false,
    defaults,
  };
}

function data(proRegistered: boolean): ExternalServicesState {
  return {
    a_share_provider: "hithink",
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
        registration_ids: proRegistered ? ["00000000-0000-4000-8000-000000000091"] : [],
        registered_active: proRegistered,
        source_selected: null,
      },
    ],
    providers: [],
    published: {
      revision: 1,
      published_at: "2026-12-23T00:00:00Z",
      state: "published",
      policy: policy(),
    },
    budget: {
      currency: "CNY",
      daily_limit: "0.00",
      monthly_limit: "0.00",
      day_spent: "0.00",
      month_spent: "0.00",
      day_reserved: "0.00",
      month_reserved: "0.00",
      revision: 1,
    },
  };
}

function policy(route?: ApiSchemas["SceneRoute"]): ServicePolicy {
  return {
    ...(route ? { routes: { "PT-010": route } } : {}),
    paused: false,
    disabled_provider_ids: [],
    scope: "authorized",
    scope_ids: [],
    daily_limit: null,
    monthly_limit: null,
  };
}

it("同一模型的多币种费用分开展示，人工上限和定价估算各自保留来源", () => {
  const service = data(true);
  const row = { code: "PT-010", model: "deepseek-flash", tokens: 15, calls: 1 };
  service.scene_spend = [
    {
      ...row,
      currency: "CNY",
      amount: "7.03174052",
      cost_sources: [
        { source: "manual_upper_bound", amount: "0.048074" },
        { source: "reported", amount: "6.98366652" },
      ],
    },
    {
      ...row,
      currency: "USD",
      amount: "0.022",
      cost_sources: [{ source: "estimated", amount: "0.022" }],
    },
  ];
  render(<SceneRouteEditor scene={scene()} data={service} policy={policy()} update={vi.fn()} />);
  const stats = within(screen.getByRole("region", { name: "模型调用统计" }));
  expect(stats.getByText("¥7.03174052")).toBeVisible();
  expect(stats.getByText("人工按上限核账（估算）").nextElementSibling).toHaveTextContent(
    "¥0.048074",
  );
  expect(stats.getByText("按供应商报告用量计价").nextElementSibling).toHaveTextContent(
    "¥6.98366652",
  );
  expect(stats.getByText("定价估算").nextElementSibling).toHaveTextContent("0.022 USD");
  expect(stats.getByText("¥0.00")).toBeVisible();
});

it("校对只编辑模型策略，不再显示自动校对或通用推荐说明", () => {
  render(
    <SceneRouteEditor
      scene={scene("PT-025")}
      data={data(true)}
      policy={policy()}
      update={vi.fn()}
    />,
  );
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByText(/日常逐字稿校对建议/)).toBeNull();
  expect(screen.getByLabelText("默认模型")).toBeVisible();
});

it("旧单路由预填四类推荐，页签独立保存编辑，支持键盘切换", async () => {
  const user = userEvent.setup();
  const summary = scene();
  summary.defaults = {
    ...defaults,
    profiles: {
      chapter_page: { ...defaults, model: "flash", thinking: false, max_tokens: 16384 },
      chapter_merge: { ...defaults, thinking: false, max_tokens: 8192 },
      overview: { ...defaults, timeout_seconds: 120 },
      detail: { ...defaults, timeout_seconds: 180 },
    },
  };
  function Editor() {
    const [value, update] = useState(policy(defaults));
    return <SceneRouteEditor scene={summary} data={data(true)} policy={value} update={update} />;
  }
  render(<Editor />);
  expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual([
    "分章分页",
    "中间归并",
    "概览",
    "详述",
  ]);
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.getByLabelText("默认模型")).toHaveValue("flash");
  const tokens = screen.getByLabelText("输出上限（Token）");
  expect(tokens).toHaveValue(16384);
  fireEvent.change(tokens, { target: { value: "15000" } });
  await user.click(screen.getByRole("tab", { name: "中间归并" }));
  expect(tokens).toHaveValue(8192);
  await user.keyboard("{ArrowRight}");
  expect(screen.getByRole("tabpanel", { name: "概览" })).toBeVisible();
  expect(screen.getByLabelText("超时（秒）")).toHaveValue(120);
  await user.keyboard("{End}");
  expect(screen.getByLabelText("超时（秒）")).toHaveValue(180);
  await user.keyboard("{Home}");
  expect(tokens).toHaveValue(15000);
});

it("Pro 未接入时标明默认偏好不会生效，并允许改用 Flash", async () => {
  const user = userEvent.setup();
  const update = vi.fn<(next: ServicePolicy) => void>();
  render(<SceneRouteEditor scene={scene()} data={data(false)} policy={policy()} update={update} />);

  const model = screen.getByLabelText("默认模型");
  expect(model).toHaveValue("pro");
  expect(screen.getByRole("option", { name: "DeepSeek Pro（待接入）" })).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent(
    "当前偏好为 DeepSeek Pro，但 Pro 尚未接入；自动任务等待 Pro 可用。",
  );
  expect(model).toHaveAccessibleDescription(
    "当前偏好为 DeepSeek Pro，但 Pro 尚未接入；自动任务等待 Pro 可用。",
  );

  await user.selectOptions(model, "flash");
  expect(update).toHaveBeenCalledOnce();
  expect(update.mock.calls[0]?.[0].routes?.["PT-010"]).toMatchObject({
    profiles: {
      chapter_page: { model: "flash", upgrade_chars: 0 },
      detail: defaults,
      overview: defaults,
      chapter_merge: defaults,
    },
  });
});

it("Pro 已接入时保持可选，不再显示回退提示", () => {
  render(<SceneRouteEditor scene={scene()} data={data(true)} policy={policy()} update={vi.fn()} />);

  expect(screen.getByRole("option", { name: "DeepSeek Pro" })).toBeEnabled();
  expect(screen.queryByRole("status")).toBeNull();
});

it("规划场景仍可预设 Pro，不把尚未运行误报为回退", () => {
  const planned = scene("PT-016", "planned");
  render(
    <SceneRouteEditor scene={planned} data={data(false)} policy={policy()} update={vi.fn()} />,
  );

  expect(screen.getByRole("option", { name: "DeepSeek Pro" })).toBeEnabled();
  expect(screen.queryByRole("status")).toBeNull();
});

it("Pro 未接入时达到升级阈值须等待", () => {
  const upgraded = {
    ...defaults,
    model: "flash" as const,
    upgrade_chars: 5000,
    comparisons: { sample: "pro" as const },
  };
  render(
    <SceneRouteEditor
      scene={scene()}
      data={data(false)}
      policy={policy(upgraded)}
      update={vi.fn()}
    />,
  );

  expect(screen.getByRole("option", { name: "DeepSeek Pro（待接入）" })).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent(
    "当前偏好为 DeepSeek Pro，但 Pro 尚未接入；达到升级阈值时等待 Pro 可用。",
  );
});

it("总结输出上限可在设置页设到 DeepSeek 模型最大的 393216 Token", () => {
  const update = vi.fn<(next: ServicePolicy) => void>();
  render(<SceneRouteEditor scene={scene()} data={data(false)} policy={policy()} update={update} />);

  const input = screen.getByLabelText("输出上限（Token）");
  expect(input).toHaveAttribute("max", String(MAX_ROUTE_OUTPUT_TOKENS));
  fireEvent.change(input, { target: { value: "393216" } });
  expect(update.mock.calls.at(-1)?.[0].routes?.["PT-010"]).toMatchObject({
    profiles: { chapter_page: { max_tokens: 393216 } },
  });
  expect(screen.queryByRole("alert")).toBeNull();
});

it("输出上限接受供应商最大值并拒绝超过上限或非正整数的值", () => {
  expect(invalidRoute({ ...defaults, max_tokens: MAX_ROUTE_OUTPUT_TOKENS })).toBe(false);
  expect(invalidRoute({ ...defaults, max_tokens: MAX_ROUTE_OUTPUT_TOKENS + 1 })).toBe(true);
  expect(invalidRoute({ ...defaults, max_tokens: 0 })).toBe(true);
  expect(invalidRoute({ ...defaults, max_tokens: 2500.5 })).toBe(true);
});

it("把模型参数错误直接显示在对应字段下方", () => {
  const invalid: ApiSchemas["SceneRoute"] = {
    ...defaults,
    model: "flash",
    max_tokens: MAX_ROUTE_OUTPUT_TOKENS + 1,
    timeout_seconds: 0,
    upgrade_chars: 500,
  };
  render(
    <SceneRouteEditor
      scene={scene()}
      data={data(true)}
      policy={policy(invalid)}
      update={vi.fn()}
    />,
  );

  const fieldError = (input: HTMLElement) => {
    const label = input.closest("label");
    if (!label) throw new Error("字段缺少标签容器");
    return within(label).getByRole("alert");
  };
  const output = screen.getByRole("spinbutton", { name: /输出上限（Token）/ });
  expect(output).toHaveAttribute("aria-invalid", "true");
  expect(fieldError(output)).toHaveTextContent("请输入 1～393216 的整数。");
  const timeout = screen.getByRole("spinbutton", { name: /超时（秒）/ });
  expect(fieldError(timeout)).toHaveTextContent("请输入 1～600 的整数。");
  const upgrade = screen.getByRole("spinbutton", { name: /自动升级至 Pro 的最少输入字符数/ });
  expect(fieldError(upgrade)).toHaveTextContent("启用自动升级时，Pro 胜场须多于 Flash。");
});
