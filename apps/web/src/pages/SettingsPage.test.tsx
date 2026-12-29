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
  expect(nav.getByRole("link", { name: "系统概况" })).toHaveAttribute("href", "/settings/status");
  expect(nav.getByRole("link", { name: "服务与密钥" })).toHaveAttribute(
    "href",
    "/settings/providers",
  );
  expect(nav.getByRole("link", { name: "用量与费用" })).toHaveAttribute(
    "href",
    "/settings/billing",
  );
  expect(nav.getAllByRole("link").map((a) => a.textContent)).toEqual([
    "系统概况",
    "服务与密钥",
    "运行设置",
    "平台授权",
    "异常与诊断",
    "用量与费用",
    "存储与备份",
    "安全与设备",
  ]);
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

it("六组导航默认隐藏规划和空组，桌面、图标、移动抽屉共享显示与展开偏好", async () => {
  const user = userEvent.setup();
  render(<App />);
  const nav = within(await screen.findByRole("navigation", { name: "主导航" }));
  const names = () =>
    nav
      .getAllByRole("button")
      .map((button) => button.getAttribute("aria-label") ?? button.textContent);
  expect(names()).toEqual([
    "管理常用入口",
    "工作台",
    "总览",
    "通知中心",
    "采集管理",
    "博主管理",
    "直播中心",
    "工程管理",
    "任务中心",
    "提示词工程",
    "词库工程",
    "系统管理",
    "系统设置",
    "显示规划中页面",
  ]);
  expect(nav.getByRole("button", { name: "直播中心" })).toHaveAttribute(
    "data-availability",
    "available",
  );
  const toggle = nav.getByRole("button", { name: "显示规划中页面", pressed: false });
  await user.click(toggle);
  expect(toggle).toHaveAttribute("aria-pressed", "true");
  expect(nav.getByRole("button", { name: "内容中心" })).toBeVisible();
  expect(nav.getByRole("button", { name: "研究分析", expanded: false })).toBeVisible();
  await user.click(nav.getByRole("button", { name: "财经情报", expanded: false }));
  const planned = nav.getByRole("button", { name: "情报中心" });
  expect(planned).toHaveAttribute("data-availability", "planned");
  expect(within(planned).getByText("规划中")).toBeVisible();
  expect(planned).toHaveAccessibleDescription("尚未接入");
  await user.click(nav.getByRole("button", { name: "工程管理" }));
  expect(nav.queryByRole("button", { name: "任务中心" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "折叠侧栏" }));
  expect(names()).toHaveLength(16);
  await user.click(screen.getByRole("button", { name: "打开导航" }));
  const mobile = within(await screen.findByRole("dialog", { name: "FinIntel 导航" }));
  expect(mobile.getByRole("button", { name: "财经情报", expanded: true })).toBeVisible();
  expect(mobile.getByRole("button", { name: "工程管理", expanded: false })).toBeVisible();
  await user.click(mobile.getByRole("button", { name: "情报中心" }));
  await waitFor(() => expect(window.location.pathname).toBe("/intelligence"));
  await user.click(nav.getByRole("button", { name: "显示规划中页面", pressed: true }));
  expect(names()).toHaveLength(10);
  expect(nav.queryByRole("button", { name: "情报中心" })).toBeNull();
  expect(await screen.findByRole("heading", { name: "情报中心" })).toBeVisible();
});

it("全局搜索与侧栏共用规划偏好，通知入口唯一，直播和词库可用旧名定位", async () => {
  const user = userEvent.setup();
  render(<App />);
  const nav = within(await screen.findByRole("navigation", { name: "主导航" }));
  async function search() {
    await user.keyboard("{Control>}k{/Control}");
    return within(await screen.findByRole("dialog", { name: "全局搜索" }));
  }
  const initial = await search();
  expect(initial.getAllByRole("button", { name: /通知中心/ })).toHaveLength(1);
  expect(initial.queryByRole("button", { name: /报告中心/ })).toBeNull();
  const input = initial.getByLabelText("全局搜索关键词");
  for (const [oldName, title] of [
    ["实时直播", "直播中心"],
    ["财经词库", "词库工程"],
    ["报告中心", null],
  ] as const) {
    await user.clear(input);
    await user.type(input, oldName);
    if (title) expect(initial.getByRole("button", { name: new RegExp(title) })).toBeVisible();
    else expect(initial.queryByRole("button", { name: /报告中心/ })).toBeNull();
  }
  await user.clear(input);
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await user.click(nav.getByRole("button", { name: "显示规划中页面" }));
  const planned = await search();
  await user.type(planned.getByLabelText("全局搜索关键词"), "报告中心");
  await user.click(planned.getByRole("button", { name: /报告中心.*规划中/ }));
  expect(await screen.findByRole("link", { name: "查看直播记录" })).toHaveAttribute(
    "href",
    "/live",
  );
});
