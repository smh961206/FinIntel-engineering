import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";

import { http, HttpResponse } from "msw";
import { sessionFixture } from "../test/fixtures";
import { server } from "../test/server";
import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";

it("主题统一在顶栏切换，旧外观链接跳转且保留浏览状态", async () => {
  const user = userEvent.setup();
  useLayoutStore.setState({
    sidebarCollapsed: true,
    viewStates: { "/tasks": { scrollTop: 80, values: {} } },
  });
  window.history.replaceState({}, "", "/settings/appearance");
  render(<App />);
  await waitFor(() => expect(window.location.pathname).toBe("/settings/providers"));
  const nav = within(await screen.findByRole("navigation", { name: "设置分区" }));
  expect(nav.queryByRole("link", { name: "外观" })).toBeNull();
  const theme = within(screen.getByRole("group", { name: "界面主题" }));
  await user.click(theme.getByRole("button", { name: "深色主题" }));
  expect(useLayoutStore.getState().theme).toBe("dark");
  await waitFor(() => expect(document.documentElement).toHaveClass("dark"));
  expect(screen.queryByText("界面密度")).toBeNull();
  expect(useLayoutStore.getState()).toMatchObject({
    sidebarCollapsed: true,
    theme: "dark",
    viewStates: { "/tasks": { scrollTop: 80, values: {} } },
  });
});

it("主导航区分已接入与尚未接入功能", async () => {
  render(<App />);
  await screen.findByRole("heading", { name: "总览" });
  const nav = within(screen.getByRole("navigation", { name: "主导航" }));
  expect(nav.getByRole("button", { name: "实时直播" })).toHaveAttribute(
    "data-availability",
    "available",
  );
  const user = userEvent.setup();
  expect(
    nav
      .getAllByRole("button")
      .map((button) => button.getAttribute("aria-label") ?? button.textContent),
  ).toEqual([
    "工作台",
    "总览",
    "实时直播",
    "博主管理",
    "任务中心",
    "内容与情报",
    "财经研究",
    "系统管理",
    "财经词库",
    "提示词工程",
    "系统设置",
  ]);
  expect(nav.queryByRole("button", { name: "情报中心" })).toBeNull();
  await user.click(nav.getByRole("button", { name: "内容与情报", expanded: false }));
  const planned = nav.getByRole("button", { name: "情报中心" });
  expect(planned).toHaveAttribute("data-availability", "planned");
  expect(within(planned).getByText("规划中")).toBeVisible();
  expect(planned).toHaveAccessibleDescription("尚未接入");
  await user.click(nav.getByRole("button", { name: "工作台" }));
  expect(nav.queryByRole("button", { name: "任务中心" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "折叠侧栏" }));
  expect(nav.getAllByRole("button")).toHaveLength(13);
  await user.click(screen.getByRole("button", { name: "打开导航" }));
  const mobile = within(await screen.findByRole("dialog", { name: "FinIntel 导航" }));
  expect(mobile.getByRole("button", { name: "内容与情报", expanded: true })).toBeVisible();
  expect(mobile.getByRole("button", { name: "工作台", expanded: false })).toBeVisible();
  await user.click(mobile.getByRole("button", { name: "情报中心" }));
  await waitFor(() => expect(window.location.pathname).toBe("/intelligence"));
});

it("专用全局设置校验金额与阶段依赖，单独保存默认值", async () => {
  const user = userEvent.setup();
  const url = "*/api/v1/settings/live-ai";
  const settings = {
    asr: false,
    correction: false,
    reading: false,
    timeline: false,
    summary: false,
    session_cny: "0",
    day_cny: "0",
    month_cny: "0",
  };
  const changed = {
    ...settings,
    asr: true,
    reading: true,
    timeline: false,
    summary: false,
    session_cny: "1.25",
    day_cny: "5",
    month_cny: "50",
  };
  server.use(
    http.get(url, () => HttpResponse.json({ revision: 3, settings })),
    http.put(url, async ({ request }) => {
      expect(request.headers.get("If-Match")).toBe('"live-ai-revision-3"');
      expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
      expect(await request.json()).toEqual(changed);
      return HttpResponse.json({ revision: 4, settings: changed });
    }),
  );
  window.history.replaceState({}, "", "/settings/providers");
  render(<App />);
  await user.click(await screen.findByRole("link", { name: "直播自动处理" }));
  const card = within(await screen.findByRole("region", { name: "直播自动处理" }));
  const save = card.getByRole("button", { name: "保存全局设置" });
  expect(card.queryByText("继承全局")).toBeNull();
  expect(card.getByRole("switch", { name: "自动校对" })).toBeDisabled();
  await user.click(card.getByRole("switch", { name: "自动转写" }));
  await user.click(card.getByRole("switch", { name: "自动语义分段" }));
  expect(save).toBeDisabled();
  for (const [period, amount] of [
    ["单场", "1.25"],
    ["单日", "5"],
    ["单月", "50"],
  ] as const) {
    const field = card.getByLabelText(period + "预算");
    await user.clear(field);
    await user.type(field, amount);
  }
  await user.click(save);
  expect(await card.findByText("设置已保存")).toBeVisible();
  expect(save).toBeDisabled();
  expect(card.getByLabelText("单场预算")).toHaveValue("1.25");
});

it("设置分区保留草稿，关闭时可取消或只放弃本次编辑", async () => {
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/settings/live-ai");
  server.use(
    http.get("*/api/v1/settings/live-ai", () =>
      HttpResponse.json({
        revision: 1,
        settings: {
          asr: false,
          correction: false,
          reading: false,
          timeline: false,
          summary: false,
          session_cny: "1",
          day_cny: "5",
          month_cny: "20",
        },
      }),
    ),
  );
  render(<App />);
  const field = await screen.findByLabelText("单场预算");
  await user.clear(field);
  await user.type(field, "12");
  await user.click(screen.getByRole("link", { name: "外部服务" }));
  await user.click(await screen.findByRole("link", { name: "直播自动处理" }));
  expect(await screen.findByLabelText("单场预算")).toHaveValue("12");
  const close = screen.getByRole("button", { name: "关闭 系统设置" });
  await user.click(close);
  await user.click(await screen.findByRole("button", { name: "取消关闭" }));
  expect(screen.getByLabelText("单场预算")).toHaveValue("12");
  await user.click(close);
  await user.click(await screen.findByRole("button", { name: "放弃并关闭" }));
  expect(useLayoutStore.getState().viewStates["/settings"]?.values["live-ai-draft"]).toBe("null");
});
