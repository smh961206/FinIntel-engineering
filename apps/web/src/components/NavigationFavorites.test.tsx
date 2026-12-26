import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";

import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";

it("右键固定并用键盘排序，复用原标签及筛选，取消固定回到原分组", async () => {
  const user = userEvent.setup();
  useLayoutStore.setState({
    tabs: [
      { path: "/", title: "总览" },
      { path: "/notifications?filter=active", title: "通知中心" },
    ],
    showPlanned: true,
  });
  render(<App />);
  const nav = within(await screen.findByRole("navigation", { name: "主导航" }));
  const tabs = useLayoutStore.getState().tabs;
  fireEvent.contextMenu(nav.getByRole("button", { name: "通知中心" }));
  const manager = within(await screen.findByRole("dialog", { name: "管理常用入口" }));
  expect(manager.queryByRole("button", { name: "固定内容中心" })).toBeNull();
  await waitFor(() => expect(manager.getByRole("button", { name: "固定通知中心" })).toHaveFocus());
  await user.keyboard("{Enter}");
  await user.click(manager.getByRole("button", { name: "固定任务中心" }));
  const up = manager.getByRole("button", { name: "上移任务中心" });
  up.focus();
  await user.keyboard("{Enter}");
  expect(useLayoutStore.getState().favoritePaths).toEqual(["/tasks", "/notifications"]);
  expect(up).toHaveAttribute("aria-disabled", "true");
  expect(useLayoutStore.getState().tabs).toEqual(tabs);
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  const common = within(nav.getByRole("list", { name: "常用" }));
  expect(common.getAllByRole("button").map((item) => item.getAttribute("aria-label"))).toEqual([
    "任务中心",
    "通知中心",
  ]);
  expect(nav.getAllByRole("button", { name: "通知中心" })).toHaveLength(1);
  await user.click(common.getByRole("button", { name: "通知中心" }));
  await waitFor(() => expect(window.location.search).toBe("?filter=active"));
  expect(screen.getAllByRole("tab", { name: "通知中心" })).toHaveLength(1);
  await user.click(nav.getByRole("button", { name: "管理常用入口" }));
  await user.click(await screen.findByRole("button", { name: "取消固定通知中心" }));
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(
    within(nav.getByRole("list", { name: "工作台" })).getByRole("button", { name: "通知中心" }),
  ).toHaveAttribute("aria-current", "page");
});

it("图标侧栏与移动抽屉共用常用入口，关闭管理面板保留移动抽屉", async () => {
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "折叠侧栏" }));
  await user.click(screen.getByRole("button", { name: "打开导航" }));
  const drawer = within(await screen.findByRole("dialog", { name: "FinIntel 导航" }));
  await user.click(drawer.getByRole("button", { name: "管理常用入口" }));
  const manager = within(await screen.findByRole("dialog", { name: "管理常用入口" }));
  await user.click(manager.getByRole("button", { name: "固定博主管理" }));
  await user.click(manager.getByRole("button", { name: "关闭" }));
  const group = within(await drawer.findByRole("list", { name: "常用" }));
  await user.click(group.getByRole("button", { name: "博主管理" }));
  await waitFor(() => expect(window.location.pathname).toBe("/creators"));
  const nav = within(await screen.findByRole("navigation", { name: "主导航" }));
  expect(nav.getAllByRole("button", { name: "博主管理" })).toHaveLength(1);
  expect(nav.getByRole("list", { name: "常用" })).toContainElement(
    nav.getByRole("button", { name: "博主管理" }),
  );
});

it("常用偏好只恢复可用的一级路径，去重并丢弃失效、规划、携参或外部链接", async () => {
  const key = "finintel-layout-v1";
  window.localStorage.setItem(
    key,
    JSON.stringify({
      state: {
        favoritePaths: [
          "/tasks",
          "/tasks",
          "/reports",
          "/gone",
          "/live?filter=all",
          "https://example.invalid",
          "/creators",
          null,
        ],
      },
      version: 0,
    }),
  );
  await useLayoutStore.persist.rehydrate();
  expect(useLayoutStore.getState().favoritePaths).toEqual(["/tasks", "/creators"]);
  useLayoutStore.getState().setFavoritePaths(["/glossary", "/prompts"]);
  expect(window.localStorage.getItem(key)).toContain('"favoritePaths":["/glossary","/prompts"]');
});
