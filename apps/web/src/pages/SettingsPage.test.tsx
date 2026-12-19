import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";

import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";

it("外观设置只管理主题和界面密度，不改动浏览状态", async () => {
  const user = userEvent.setup();
  useLayoutStore.setState({
    sidebarCollapsed: true,
    viewStates: { "/tasks": { scrollTop: 80, values: {} } },
  });
  window.history.replaceState({}, "", "/settings/appearance");
  render(<App />);
  const page = within(await screen.findByTestId("settings-appearance"));
  const theme = within(page.getByRole("group", { name: "界面主题" }));
  await user.click(theme.getByRole("button", { name: "深色" }));
  expect(useLayoutStore.getState().theme).toBe("dark");
  await waitFor(() => expect(document.documentElement).toHaveClass("dark"));

  await user.click(page.getByRole("button", { name: /紧凑/ }));
  expect(useLayoutStore.getState().density).toBe("compact");
  await waitFor(() => expect(document.documentElement.dataset.density).toBe("compact"));
  expect(page.queryByText("市场颜色")).toBeNull();
  expect(page.queryByRole("button", { name: "恢复默认布局" })).toBeNull();
  expect(useLayoutStore.getState()).toMatchObject({
    sidebarCollapsed: true,
    theme: "dark",
    density: "compact",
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
