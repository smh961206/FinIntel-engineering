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
  const planned = nav.getByRole("button", { name: "情报中心" });
  expect(planned).toHaveAttribute("data-availability", "planned");
  expect(within(planned).getByText("未接入")).toBeVisible();
});
