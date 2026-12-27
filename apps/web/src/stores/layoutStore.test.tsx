import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ThemeController } from "../components/themeController";
import {
  isPinnedTab,
  openedTabPath,
  tabPathAfterClosingActive,
  tabsToClose,
  useLayoutStore,
} from "./layoutStore";

const taskPath = (index: number) =>
  "/tasks/00000000-0000-0000-0000-" + String(index).padStart(12, "0");
const sessionId = "ba4d2954-aa94-403e-8cd8-796992cff161";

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
    useLayoutStore.getState().openTab({ path: taskPath(1), title: "任务中心" });
    useLayoutStore.getState().openTab({ path: taskPath(1), title: "任务中心" });
    useLayoutStore.getState().openTab({ path: taskPath(2), title: "任务中心" });
    useLayoutStore.getState().setSidebarCollapsed(true);

    expect(useLayoutStore.getState().tabs).toEqual([
      { path: "/", title: "总览" },
      { path: "/tasks?state=WAITING_AUTH", title: "任务中心" },
      { path: taskPath(1), title: "任务中心" },
      { path: taskPath(2), title: "任务中心" },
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
    expect(persisted.state?.tabHistory).toEqual([taskPath(2), taskPath(1), "/tasks"]);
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

  it("直接访问含未登记参数的地址时只在内存保留，刷新不扩大任务范围", async () => {
    const { openTab, toggleTabPin, setTabScroll } = useLayoutStore.getState();
    const unsafe = [
      "/tasks?live_session_id=" + sessionId + "&sequence=0&token=fixture",
      "/settings/providers?key=fixture",
      "/live?monitor=all&returnUrl=fixture",
    ];
    openTab({ path: "/notifications?filter=unread", title: "通知" });
    for (const path of unsafe) {
      openTab({ path, title: "临时标签" });
      toggleTabPin(path);
      setTabScroll(path, 123);
    }
    expect(useLayoutStore.getState().tabs.map((tab) => tab.path)).toContain(unsafe[0]);
    const saved = localStorage.getItem("finintel-layout-v1");
    expect(saved).not.toContain("fixture");
    expect(saved).not.toContain("临时标签");
    await useLayoutStore.persist.rehydrate();
    expect(useLayoutStore.getState()).toMatchObject({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/notifications?filter=unread", title: "通知" },
      ],
      tabHistory: ["/notifications"],
    });
    expect(useLayoutStore.getState().viewStates).toEqual({});
  });

  it("总览来源、费用定位和固定首页刷新后保持原有范围", async () => {
    const overview = "/tasks?from=overview&state=active&kind=live.summary&search=1";
    const billing = "/settings/billing?task=" + sessionId;
    const { openTab } = useLayoutStore.getState();
    openTab({ path: overview, title: "总览任务" });
    openTab({ path: billing, title: "费用" });
    openTab({ path: "/", title: "总览" });
    await useLayoutStore.persist.rehydrate();
    expect(useLayoutStore.getState().tabs.map((tab) => tab.path)).toEqual(["/", overview, billing]);
    expect(useLayoutStore.getState().tabHistory).toEqual(["/", "/settings", "/tasks"]);
  });

  it("旧记录按完整路径恢复，拒绝未登记的来源、历史和视图键，保留合法的独立偏好", async () => {
    const unsafe = taskPath(3) + "?from=live&live_session_id=" + sessionId + "&token=fixture";
    const scoped = "/tasks?live_session_id=" + sessionId + "&sequence=0";
    const detail = taskPath(1) + "?from=live&live_session_id=" + sessionId;
    const preferred = {
      "/": { values: {}, scrollTop: 9 },
      "/tasks": { values: { "tasks.search": '"原筛选"' } },
      "/prompts": { values: { "prompt-editor-view": '"editor"' } },
    };
    localStorage.setItem(
      "finintel-layout-v1",
      JSON.stringify({
        version: 0,
        state: {
          tabs: [
            { path: unsafe, title: "异常详情", pinned: true },
            { path: "/settings/providers?key=fixture", title: "设置" },
            { path: "/unknown", title: "未知" },
            { path: scoped, title: "单场任务", pinned: true },
            { path: detail, title: "来源任务" },
          ],
          tabHistory: ["/tasks?token=fixture", unsafe, "/settings", detail, "/", "/tasks"],
          viewStates: {
            ...preferred,
            [unsafe]: { values: { query: "fixture" } },
            "/live?monitor=all": { values: {} },
            "/unknown": { values: {} },
          },
        },
      }),
    );
    await useLayoutStore.persist.rehydrate();
    expect(useLayoutStore.getState().tabs).toEqual([
      { path: "/", title: "总览" },
      { path: scoped, title: "单场任务", pinned: true },
      { path: detail, title: "来源任务" },
    ]);
    expect(useLayoutStore.getState().tabHistory).toEqual([taskPath(1), "/", "/tasks"]);
    expect(useLayoutStore.getState().viewStates).toEqual(preferred);
    useLayoutStore.getState().setTheme("dark");
    expect(localStorage.getItem("finintel-layout-v1")).not.toContain("fixture");
    await useLayoutStore.persist.rehydrate();
    expect(openedTabPath("/tasks")).toBe(scoped);
    expect(openedTabPath(taskPath(1))).toBe(detail);
    expect(useLayoutStore.getState().viewStates).toEqual(preferred);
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
          path: taskPath(index + 1),
          title: `任务 ${index + 1}`,
        })),
      ],
    });

    useLayoutStore.getState().openTab({ path: taskPath(15), title: "任务 15" });
    useLayoutStore.getState().openTab({ path: "/live", title: "直播中心" });

    const tabs = useLayoutStore.getState().tabs;
    expect(tabs).toHaveLength(17);
    expect(tabs[0]).toEqual({ path: "/", title: "总览" });
    expect(tabs[1]).toEqual({ path: "/live", title: "直播中心" });
    expect(tabs.at(-1)).toEqual({ path: taskPath(15), title: "任务 15" });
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

describe("应用标签固定与后台打开", () => {
  const state = useLayoutStore.getState;
  const tab = (path: string) => ({ path, title: path });
  const paths = () => state().tabs.map((item) => item.path);
  const pins = () =>
    state()
      .tabs.filter(isPinnedTab)
      .map((item) => item.path);

  it("固定项在总览后，可在组内排序，激活、变更查询和刷新均保留固定偏好", async () => {
    const { openTab, toggleTabPin, moveTab } = state();
    for (const path of ["/contents", "/tasks", "/reports", "/live"]) openTab(tab(path));
    const history = state().tabHistory;
    toggleTabPin("/live");
    toggleTabPin("/tasks");
    toggleTabPin("/");
    toggleTabPin("/missing");
    expect(paths()).toEqual(["/", "/live", "/tasks", "/contents", "/reports"]);
    moveTab("/tasks", "/live", "before");
    moveTab("/reports", "/contents", "before");
    moveTab("/live", "/reports", "after");
    moveTab("/reports", "/tasks", "before");
    moveTab("/tasks", "/", "before");
    expect(state().tabHistory).toEqual(history);
    openTab(tab("/tasks?state=SUCCESS"));
    expect(paths()).toEqual(["/", "/tasks?state=SUCCESS", "/live", "/reports", "/contents"]);
    await useLayoutStore.persist.rehydrate();
    expect(pins()).toEqual(["/", "/tasks?state=SUCCESS", "/live"]);
    toggleTabPin("/tasks");
    expect(paths()).toEqual(["/", "/live", "/tasks?state=SUCCESS", "/reports", "/contents"]);
    expect(pins()).toEqual(["/", "/live"]);
  });

  it("旧版、错误类型的固定值和重复标签安全合并，只信任布尔 true", async () => {
    localStorage.setItem(
      "finintel-layout-v1",
      JSON.stringify({
        version: 0,
        state: {
          tabs: [
            tab("/reports"),
            { ...tab("/tasks"), pinned: "true" },
            { ...tab("/live"), pinned: true },
            { ...tab("/tasks?state=SUCCESS"), pinned: true },
          ],
        },
      }),
    );
    await useLayoutStore.persist.rehydrate();
    expect(paths()).toEqual(["/", "/live", "/reports", "/tasks"]);
    expect(pins()).toEqual(["/", "/live"]);
  });

  it("后台打开保持当前访问历史和已打开对象的筛选，避开固定区", () => {
    const { openTab, toggleTabPin, openBackgroundTab } = state();
    for (const path of [
      "/tasks?state=SUCCESS",
      "/live",
      "/settings/billing",
      "/tasks?state=SUCCESS",
    ])
      openTab(tab(path));
    toggleTabPin("/tasks");
    toggleTabPin("/live");
    const history = state().tabHistory;
    openBackgroundTab(tab("/settings/status"));
    openBackgroundTab(tab("/tasks?state=failed"));
    openBackgroundTab(tab("/reports"));
    expect(paths()).toEqual([
      "/",
      "/tasks?state=SUCCESS",
      "/live",
      "/reports",
      "/settings/billing",
    ]);
    expect(state().tabHistory).toEqual(history);
    openTab(tab("/reports"));
    openBackgroundTab(tab("/contents"));
    openBackgroundTab(tab("//outside.invalid"));
    openBackgroundTab(tab("/live?token=private"));
    openBackgroundTab(tab("/tasks?returnUrl=other"));
    expect(paths()).toEqual([
      "/",
      "/tasks?state=SUCCESS",
      "/live",
      "/reports",
      "/contents",
      "/settings/billing",
    ]);
    expect(state().tabHistory).toEqual(["/reports", ...history]);
  });

  it("批量操作的确认范围与关闭结果一致，保留固定项和访问历史", () => {
    const { openTab, toggleTabPin, closeRightTabs, closeAllTabs, closeOtherTabs } = state();
    for (const path of ["/live", "/tasks", "/reports", "/contents"]) openTab(tab(path));
    toggleTabPin("/live");
    toggleTabPin("/tasks");
    expect(tabsToClose(state().tabs, "right", "/live")).toEqual([
      tab("/reports"),
      tab("/contents"),
    ]);
    closeOtherTabs("/missing");
    closeRightTabs("/reports");
    expect(paths()).toEqual(["/", "/live", "/tasks", "/reports"]);
    openTab(tab("/contents"));
    closeOtherTabs("/contents");
    expect(paths()).toEqual(["/", "/live", "/tasks", "/contents"]);
    openTab(tab("/live"));
    closeAllTabs();
    expect(paths()).toEqual(["/", "/live", "/tasks"]);
    expect(state().closedPaths).toEqual(["/contents", "/reports"]);
    expect(state().tabHistory).toEqual(["/live", "/tasks"]);
    expect(tabsToClose(state().tabs, "all")).toEqual([]);
    expect(tabsToClose(state().tabs, "others", "/tasks")).toEqual([]);
    expect(tabsToClose(state().tabs, "right", "/")).toEqual([]);
  });

  it("手动关闭后找回固定标签，失效或被淘汰的记录不再保留固定状态", () => {
    const { openTab, toggleTabPin, closeTab, openBackgroundTab } = state();
    openTab(tab("/live"));
    toggleTabPin("/live");
    openTab(tab("/contents"));
    closeTab("/live");
    expect(state().closedPaths).toEqual(["/live"]);
    expect(localStorage.getItem("finintel-layout-v1")).not.toContain("closedPinnedPaths");
    openBackgroundTab(tab("/live"));
    expect(pins()).toEqual(["/", "/live"]);
    expect(state().closedPaths).toEqual([]);
    expect(state().tabHistory).toEqual(["/contents"]);
    closeTab("/live");
    closeTab("/live", "invalid");
    expect(state().closedPinnedPaths).toEqual([]);
    openTab(tab("/live"));
    expect(pins()).toEqual(["/"]);
    toggleTabPin("/live");
    closeTab("/live");
    for (let i = 0; i < 20; i++) {
      const path = "/tasks/00000000-0000-0000-0000-" + String(i).padStart(12, "0");
      openTab(tab(path));
      closeTab(path);
    }
    expect(state().closedPaths).toHaveLength(20);
    expect(state().closedPinnedPaths).toEqual([]);
  });
});
