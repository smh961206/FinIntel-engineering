import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ThemeController } from "../components/themeController";
import { useLayoutStore } from "./layoutStore";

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
      state?: { sidebarCollapsed?: boolean; tabs?: unknown[] };
    };
    expect(persisted.state?.sidebarCollapsed).toBe(true);
    expect(persisted.state?.tabs).toHaveLength(4);
    expect(persisted.state?.tabs).toContainEqual({
      path: "/tasks?state=WAITING_AUTH",
      title: "任务中心",
    });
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

  it("closes current, other and all tabs while keeping the overview pinned", () => {
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/live", title: "实时直播" },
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

  it("keeps the overview first when the tab limit evicts an older tab", () => {
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        ...Array.from({ length: 11 }, (_, index) => ({
          path: `/tasks/${index + 1}`,
          title: `任务 ${index + 1}`,
        })),
      ],
    });

    useLayoutStore.getState().openTab({ path: "/tasks/12", title: "任务 12" });

    const tabs = useLayoutStore.getState().tabs;
    expect(tabs).toHaveLength(12);
    expect(tabs[0]).toEqual({ path: "/", title: "总览" });
    expect(tabs.at(-1)).toEqual({ path: "/tasks/12", title: "任务 12" });
    expect(tabs.some((tab) => tab.path === "/tasks/1")).toBe(false);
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
});
