import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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

it("自动校对默认关闭，开启时保留模型和评测", async () => {
  const update = vi.fn<(next: ServicePolicy) => void>();
  render(
    <SceneRouteEditor
      scene={scene("PT-025")}
      data={data(true)}
      policy={policy()}
      update={update}
    />,
  );
  const toggle = screen.getByRole("checkbox", { name: /自动校对/ });
  expect(toggle).not.toBeChecked();
  await userEvent.click(toggle);
  expect(update.mock.calls[0]?.[0].routes?.["PT-025"]).toEqual({ ...defaults, auto_apply: true });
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
