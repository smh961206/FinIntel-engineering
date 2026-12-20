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
  const state: ApiSchemas["ExternalServicesState"] = {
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
  server.use(
    http.get("*/api/v1/external-services", () => HttpResponse.json({ ...state, published })),
    http.get("*/api/v1/external-services/versions", () =>
      HttpResponse.json({ items: [...versions].reverse() }),
    ),
    http.get("*/api/v1/live-sessions", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.post("*/api/v1/external-services/versions", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["ExternalServicePolicyWrite"];
      expect(body.base_revision).toBe(published.revision);
      expect(request.headers.get("Idempotency-Key")).toBeTruthy();
      expect(body.policy).toMatchObject({
        disabled_provider_ids: [id],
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
  await screen.findByTestId("settings-appearance");
  const settings = screen.getByRole("navigation", { name: "设置分区" });
  await user.click(within(settings).getByRole("link", { name: "外部服务" }));
  await screen.findByRole("heading", { name: "外部服务管理" });
  expect(screen.getByText("https://api.deepseek.com/v1/tools/asr")).toBeVisible();
  const toggle = screen.getByRole("switch", { name: "deepseek-tools-asr 调用准入" });
  expect(toggle).toHaveAttribute("aria-checked", "true");
  await user.click(toggle);
  expect(toggle).toHaveAttribute("aria-checked", "false");
  await user.click(screen.getByRole("button", { name: "调用策略" }));
  await user.type(screen.getByRole("textbox", { name: /每日附加上限/ }), "0.5");
  await user.type(screen.getByRole("textbox", { name: /每月附加上限/ }), "1.5");
  await user.selectOptions(screen.getByRole("combobox", { name: "调用范围" }), "sessions");
  await user.type(screen.getByRole("textbox", { name: "范围完整编号" }), session);
  await user.click(screen.getByRole("button", { name: "添加" }));
  expect(publishedCount).toBe(0);
  await user.click(screen.getByRole("button", { name: "发布策略" }));
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "确认发布" }));
  await screen.findByText("V1 已发布");
  expect(publishedCount).toBe(1);
  await user.click(screen.getByRole("button", { name: "调用记录" }));
  expect(screen.getByText("0.0067 CNY", { exact: false })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "版本历史" }));
  const dialog = screen.getByRole("dialog");
  await within(dialog).findByText("V0");
  const initialVersion = within(dialog).getAllByRole("button", { name: "载入为新草稿" })[1];
  if (!initialVersion) throw new Error("缺少初始策略版本");
  await user.click(initialVersion);
  await waitFor(() => expect(screen.getByText("未发布草稿")).toBeVisible());
  expect(publishedCount).toBe(1);
});
