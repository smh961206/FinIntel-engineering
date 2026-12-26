import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ThemeController } from "../components/themeController";
import { openedTabPath, tabPathAfterClosingActive, useLayoutStore } from "./layoutStore";

describe("layout preferences", () => {
  it("keeps one tab per primary page and one unique tab per detail content ID", () => {
    useLayoutStore.setState({
      tabs: [{ path: "/", title: "总览" }],
      sidebarCollapsed: false,
      theme: "system",
      taskStateFilter: "",
    });

    useLayoutStore.getState().openTab({ path: "/tasks", title: "任务中心" });
    useLayoutStore.getState().openTab({ path: "/tasks", title: "任务中心" });
    useLayoutStore.getState().openTab({ path: "/tasks/", title: "任务中心" });
    useLayoutStore.getState().openTab({ path: "/tasks?state=WAITING_AUTH", title: "任务中心" });
    useLayoutStore.getState().openTab({ path: "/tasks/task-1", title: "任务中心" });
    useLayoutStore.getState().openTab({ path: "/tasks/task-1", title: "任务中心" });
    useLayoutStore.getState().openTab({ path: "/tasks/task-2", title: "任务中心" });
    useLayoutStore.getState().setSidebarCollapsed(true);

    expect(useLayoutStore.getState().tabs).toEqual([
      { path: "/", title: "总览" },
      { path: "/tasks?state=WAITING_AUTH", title: "任务中心" },
      { path: "/tasks/task-1", title: "任务中心" },
      { path: "/tasks/task-2", title: "任务中心" },
    ]);
    const persisted = JSON.parse(window.localStorage.getItem("finintel-layout-v1") ?? "{}") as {
      state?: { sidebarCollapsed?: boolean; tabs?: unknown[]; tabHistory?: unknown[] };
    };
    expect(persisted.state?.sidebarCollapsed).toBe(true);
    expect(persisted.state?.tabs).toHaveLength(4);
    expect(persisted.state?.tabs).toContainEqual({
      path: "/tasks?state=WAITING_AUTH",
      title: "任务中心",
    });
    expect(persisted.state?.tabHistory).toEqual(["/tasks/task-2", "/tasks/task-1", "/tasks"]);
    expect(openedTabPath("/tasks")).toBe("/tasks?state=WAITING_AUTH");
    expect(persisted.state).toMatchObject({ taskStateFilter: "" });
  });

  it("resolves the system theme through prefers-color-scheme", () => {
    Object.defineProperty(window, "matchMedia", {
      configurable: true,
      value: (query: string) => ({
        matches: query.includes("dark"),
        media: query,
        onchange: null,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        addListener: () => undefined,
        removeListener: () => undefined,
        dispatchEvent: () => false,
      }),
    });
    useLayoutStore.setState({ theme: "system" });

    render(<ThemeController />);

    expect(document.documentElement).toHaveClass("dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("忽略已移除的市场颜色和界面密度偏好，同时保留主题", async () => {
    window.localStorage.setItem(
      "finintel-layout-v1",
      JSON.stringify({
        state: {
          theme: "dark",
          density: "compact",
          marketColors: "green-up",
          sidebarCollapsed: true,
          tabs: [{ path: "/", title: "总览" }],
          viewStates: {},
        },
        version: 0,
      }),
    );

    await useLayoutStore.persist.rehydrate();

    expect(useLayoutStore.getState()).toMatchObject({
      theme: "dark",
      sidebarCollapsed: true,
    });
    expect("marketColors" in useLayoutStore.getState()).toBe(false);
    expect("density" in useLayoutStore.getState()).toBe(false);
  });

  it("closes current, other and all tabs while keeping the overview pinned", () => {
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/live", title: "直播中心" },
        { path: "/contents", title: "内容中心" },
        { path: "/tasks", title: "任务中心" },
      ],
    });

    useLayoutStore.getState().closeTab("/live");
    expect(useLayoutStore.getState().tabs.map((tab) => tab.path)).toEqual([
      "/",
      "/contents",
      "/tasks",
    ]);

    useLayoutStore.getState().closeOtherTabs("/contents");
    expect(useLayoutStore.getState().tabs.map((tab) => tab.path)).toEqual(["/", "/contents"]);

    useLayoutStore.getState().closeAllTabs();
    expect(useLayoutStore.getState().tabs).toEqual([{ path: "/", title: "总览" }]);
  });

  it("keeps activation history independent from tab order and prunes closed tabs", () => {
    useLayoutStore.setState({
      tabs: [{ path: "/", title: "总览" }],
      tabHistory: [],
    });
    const { openTab, closeTab, closeOtherTabs, closeAllTabs } = useLayoutStore.getState();

    openTab({ path: "/live", title: "直播中心" });
    openTab({ path: "/tasks", title: "任务中心" });
    openTab({ path: "/contents", title: "内容中心" });
    openTab({ path: "/tasks?state=SUCCESS", title: "任务中心" });
    expect(useLayoutStore.getState().tabHistory).toEqual(["/tasks", "/contents", "/live"]);

    closeTab("/contents");
    expect(useLayoutStore.getState().tabHistory).toEqual(["/tasks", "/live"]);
    openTab({ path: "/", title: "总览" });
    closeTab("/live");
    expect(useLayoutStore.getState().tabHistory).toEqual(["/", "/tasks"]);

    closeOtherTabs("/tasks");
    expect(useLayoutStore.getState().tabHistory).toEqual(["/", "/tasks"]);
    closeAllTabs();
    expect(useLayoutStore.getState().tabHistory).toEqual([]);
  });

  it("returns to the latest surviving tab, then the rightmost tab, then the overview", () => {
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/contents", title: "内容中心" },
        { path: "/tasks", title: "任务中心" },
        { path: "/live", title: "直播中心" },
        { path: "/reports", title: "报告中心" },
      ],
      tabHistory: ["/tasks", "/contents"],
    });
    const { closeTab } = useLayoutStore.getState();

    closeTab("/tasks");
    expect(tabPathAfterClosingActive()).toBe("/contents");
    closeTab("/contents");
    expect(tabPathAfterClosingActive()).toBe("/reports");
    closeTab("/reports");
    expect(tabPathAfterClosingActive()).toBe("/live");
    closeTab("/live");
    expect(tabPathAfterClosingActive()).toBe("/");
  });

  it("sanitizes persisted activation history against restored tabs", async () => {
    window.localStorage.setItem(
      "finintel-layout-v1",
      JSON.stringify({
        state: {
          tabs: [
            { path: "/", title: "总览" },
            { path: "/contents", title: "内容中心" },
            { path: "/tasks?state=SUCCESS", title: "任务中心" },
          ],
          tabHistory: ["/tasks?ignored=query", "/missing", "/tasks", "/contents", 7, "/contents"],
        },
        version: 0,
      }),
    );

    await useLayoutStore.persist.rehydrate();

    expect(useLayoutStore.getState().tabHistory).toEqual(["/tasks", "/contents"]);
  });

  it("inserts each new tab directly after the tab it was opened from", () => {
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/contents", title: "内容中心" },
        { path: "/tasks", title: "任务中心" },
        { path: "/live", title: "直播中心" },
      ],
      tabHistory: ["/contents"],
    });
    const { openTab } = useLayoutStore.getState();

    openTab({ path: "/contents/detail", title: "内容详情" });
    openTab({ path: "/tasks/7", title: "任务详情" });

    expect(useLayoutStore.getState().tabs.map((tab) => tab.path)).toEqual([
      "/",
      "/contents",
      "/contents/detail",
      "/tasks/7",
      "/tasks",
      "/live",
    ]);
    expect(useLayoutStore.getState().tabHistory).toEqual([
      "/tasks/7",
      "/contents/detail",
      "/contents",
    ]);
  });

  it("moves tabs in both directions and restores the saved order by route identity", async () => {
    const initial = [
      { path: "/", title: "总览" },
      { path: "/live", title: "直播中心" },
      { path: "/tasks?state=SUCCESS", title: "任务中心" },
      { path: "/creators", title: "博主管理" },
    ];
    useLayoutStore.setState({ tabs: initial });
    const { moveTab, openTab } = useLayoutStore.getState();
    moveTab("/creators", "/live", "before");
    moveTab("/live", "/tasks", "after");
    moveTab("/", "/live", "after");
    moveTab("/live", "/", "before");
    moveTab("/missing", "/live", "before");
    moveTab("/live", "/missing", "after");
    moveTab("/live", "/live", "before");
    openTab({ path: "/tasks?state=FAILED", title: "任务中心" });
    const expected = ["/", "/creators", "/tasks?state=FAILED", "/live"];
    expect(useLayoutStore.getState().tabs.map((tab) => tab.path)).toEqual(expected);
    await useLayoutStore.persist.rehydrate();
    expect(useLayoutStore.getState().tabs.map((tab) => tab.path)).toEqual(expected);
  });

  it("retains earlier tabs after opening more than twelve and reuses their original positions", async () => {
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/live", title: "直播中心" },
        ...Array.from({ length: 14 }, (_, index) => ({
          path: `/tasks/${index + 1}`,
          title: `任务 ${index + 1}`,
        })),
      ],
    });

    useLayoutStore.getState().openTab({ path: "/tasks/15", title: "任务 15" });
    useLayoutStore.getState().openTab({ path: "/live", title: "直播中心" });

    const tabs = useLayoutStore.getState().tabs;
    expect(tabs).toHaveLength(17);
    expect(tabs[0]).toEqual({ path: "/", title: "总览" });
    expect(tabs[1]).toEqual({ path: "/live", title: "直播中心" });
    expect(tabs.at(-1)).toEqual({ path: "/tasks/15", title: "任务 15" });
    await useLayoutStore.persist.rehydrate();
    expect(useLayoutStore.getState().tabs).toEqual(tabs);
  });

  it("repairs persisted tab order and restores a missing overview tab", async () => {
    window.localStorage.setItem(
      "finintel-layout-v1",
      JSON.stringify({
        state: {
          tabs: [
            { path: "/contents", title: "内容中心" },
            { path: "/", title: "旧首页" },
            { path: "/tasks", title: "任务中心" },
            { path: "/contents?tab=duplicate", title: "重复内容" },
            { path: "/settings", title: "系统设置" },
            { path: "/settings/appearance", title: "系统设置 · appearance" },
          ],
        },
        version: 0,
      }),
    );

    await useLayoutStore.persist.rehydrate();
    expect(useLayoutStore.getState().tabs).toEqual([
      { path: "/", title: "总览" },
      { path: "/contents", title: "内容中心" },
      { path: "/tasks", title: "任务中心" },
      { path: "/settings", title: "系统设置" },
    ]);

    window.localStorage.setItem(
      "finintel-layout-v1",
      JSON.stringify({
        state: { tabs: [{ path: "/contents", title: "内容中心" }] },
        version: 0,
      }),
    );
    await useLayoutStore.persist.rehydrate();
    expect(useLayoutStore.getState().tabs).toEqual([
      { path: "/", title: "总览" },
      { path: "/contents", title: "内容中心" },
    ]);
  });

  it("uses one settings tab for the default redirect and different settings sections", () => {
    const { openTab } = useLayoutStore.getState();
    openTab({ path: "/settings", title: "系统设置" });
    openTab({ path: "/settings/appearance", title: "系统设置" });
    openTab({ path: "/tasks", title: "任务中心" });
    openTab({ path: "/settings/security", title: "系统设置" });

    expect(useLayoutStore.getState().tabs.map((tab) => tab.path)).toEqual([
      "/",
      "/settings/security",
      "/tasks",
    ]);
    expect(openedTabPath("/settings")).toBe("/settings/security");
  });
});
