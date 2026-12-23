import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";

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
  expect(nav.getByRole("link", { name: "配置状态" })).toHaveAttribute("href", "/settings/status");
  expect(nav.getByRole("link", { name: "密钥与服务" })).toHaveAttribute(
    "href",
    "/settings/providers",
  );
  expect(nav.getByRole("link", { name: "用量与费用" })).toHaveAttribute(
    "href",
    "/settings/billing",
  );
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
