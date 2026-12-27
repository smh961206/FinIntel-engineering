import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { AppTab } from "../stores/layoutStore";
import { TabContextMenu } from "./TabContextMenu";

const homeTab: AppTab = { path: "/", title: "总览" };
const contentsTab: AppTab = { path: "/contents", title: "内容中心" };
const tasksTab: AppTab = { path: "/tasks", title: "任务中心" };

function renderMenu(overrides: Partial<Parameters<typeof TabContextMenu>[0]> = {}) {
  const callbacks = {
    onTogglePin: vi.fn(),
    onCloseCurrent: vi.fn(),
    onCloseOthers: vi.fn(),
    onCloseAll: vi.fn(),
    onCloseRight: vi.fn(),
    onReopen: undefined,
    onDismiss: vi.fn(),
  };
  render(
    <TabContextMenu
      tab={contentsTab}
      tabs={[homeTab, contentsTab, tasksTab]}
      x={120}
      y={80}
      {...callbacks}
      {...overrides}
    />,
  );
  return callbacks;
}

describe("TabContextMenu", () => {
  it("offers current, other and all close actions with keyboard focus support", () => {
    const callbacks = renderMenu();
    const menu = screen.getByRole("menu", { name: "标签页操作" });
    const current = screen.getByRole("menuitem", { name: "关闭当前" });
    const others = screen.getByRole("menuitem", { name: "关闭其它" });
    const all = screen.getByRole("menuitem", { name: "关闭全部" });

    expect(menu).toBeVisible();
    expect(current).toHaveFocus();
    expect(current).toBeEnabled();
    expect(others).toBeEnabled();
    expect(all).toBeEnabled();

    fireEvent.keyDown(menu, { key: "ArrowDown" });
    expect(others).toHaveFocus();
    fireEvent.keyDown(menu, { key: "End" });
    expect(all).toHaveFocus();
    fireEvent.click(all);
    expect(callbacks.onCloseAll).toHaveBeenCalledOnce();
  });

  it("disables actions that would not change the pinned overview tab", () => {
    renderMenu({ tab: homeTab, tabs: [homeTab] });

    expect(screen.getByRole("menuitem", { name: "关闭当前" })).toBeDisabled();
    expect(screen.getByRole("menuitem", { name: "关闭其它" })).toBeDisabled();
    expect(screen.getByRole("menuitem", { name: "关闭全部" })).toBeDisabled();
  });

  it("末项没有右侧标签，键盘可以直接找到可恢复项", () => {
    const onReopen = vi.fn();
    renderMenu({ tab: tasksTab, onReopen });
    expect(screen.getByRole("menuitem", { name: "关闭右侧" })).toBeDisabled();
    fireEvent.keyDown(screen.getByRole("menu"), { key: "End" });
    const reopen = screen.getByRole("menuitem", { name: "重新打开关闭的标签" });
    expect(reopen).toHaveFocus();
    fireEvent.click(reopen);
    expect(onReopen).toHaveBeenCalledOnce();
  });

  it("dismisses on outside press and returns focus on Escape", () => {
    const callbacks = renderMenu();

    fireEvent.pointerDown(document.body);
    expect(callbacks.onDismiss).toHaveBeenCalledWith(false);

    fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
    expect(callbacks.onDismiss).toHaveBeenCalledWith(true);
  });
});
