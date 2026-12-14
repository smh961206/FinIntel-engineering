import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ThemeController } from "../components/themeController";
import { useLayoutStore } from "./layoutStore";

describe("layout preferences", () => {
  it("deduplicates application tabs by route and persists the active layout", () => {
    useLayoutStore.setState({
      tabs: [{ path: "/", title: "总览" }],
      sidebarCollapsed: false,
      theme: "system",
      taskStateFilter: "",
    });

    useLayoutStore.getState().openTab({ path: "/tasks", title: "任务中心" });
    useLayoutStore.getState().openTab({ path: "/tasks?state=WAITING_AUTH", title: "任务中心" });
    useLayoutStore.getState().openTab({ path: "/tasks/task-1", title: "任务中心" });
    useLayoutStore.getState().openTab({ path: "/tasks/task-1", title: "任务中心" });
    useLayoutStore.getState().setSidebarCollapsed(true);

    expect(useLayoutStore.getState().tabs).toEqual([
      { path: "/", title: "总览" },
      { path: "/tasks?state=WAITING_AUTH", title: "任务中心" },
      { path: "/tasks/task-1", title: "任务中心" },
    ]);
    const persisted = JSON.parse(window.localStorage.getItem("finintel-layout-v1") ?? "{}") as {
      state?: { sidebarCollapsed?: boolean; tabs?: unknown[] };
    };
    expect(persisted.state?.sidebarCollapsed).toBe(true);
    expect(persisted.state?.tabs).toHaveLength(3);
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
});
