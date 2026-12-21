import { create } from "zustand";
import { persist } from "zustand/middleware";

import type { NavigationGroup } from "../components/navigation";

export type ThemePreference = "light" | "dark" | "system";

export interface AppTab {
  path: string;
  title: string;
}

export interface TabViewState {
  scrollTop?: number;
  values: Record<string, string>;
}

interface LayoutState {
  sidebarCollapsed: boolean;
  expandedGroups: Partial<Record<NavigationGroup, boolean>>;
  setGroupExpanded: (group: NavigationGroup, expanded: boolean) => void;
  mobileNavigationOpen: boolean;
  theme: ThemePreference;
  tabs: AppTab[];
  taskStateFilter: string;
  viewStates: Record<string, TabViewState>;
  setSidebarCollapsed: (collapsed: boolean) => void;
  toggleSidebar: () => void;
  setMobileNavigationOpen: (open: boolean) => void;
  setTheme: (theme: ThemePreference) => void;
  setTabValue: (tab: string, key: string, value: string) => void;
  setTabScroll: (tab: string, scrollTop: number) => void;
  setTaskStateFilter: (state: string) => void;
  openTab: (tab: AppTab) => void;
  moveTab: (path: string, targetPath: string, side: "before" | "after") => void;
  closeTab: (path: string) => void;
  closeOtherTabs: (path: string) => void;
  closeAllTabs: () => void;
}

const homeTab: AppTab = { path: "/", title: "总览" };

/**
 * Route pathnames are canonical tab identities.
 * Primary pages therefore keep one tab per route, while detail routes retain
 * their content ID and stay unique per opened object. Query strings are state
 * within a tab and never create another tab.
 */
export function tabIdentity(path: string): string {
  const pathname = (path.split(/[?#]/, 1)[0] ?? path).replace(/\/+$/, "") || "/";
  // 设置区是一级工作区，默认重定向和内部子区复用同一标签。
  return /^\/settings(?:\/[^/]+)?$/.test(pathname) ? "/settings" : pathname;
}

function stringTabs(value: unknown): AppTab[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((item) => {
    if (typeof item !== "object" || item === null) {
      return [];
    }
    const candidate = item as { path?: unknown; title?: unknown };
    if (
      typeof candidate.path !== "string" ||
      typeof candidate.title !== "string" ||
      !candidate.path.startsWith("/") ||
      candidate.path.startsWith("//")
    ) {
      return [];
    }
    return [{ path: candidate.path, title: candidate.title }];
  });
}

function normalizeTabs(tabs: readonly AppTab[]): AppTab[] {
  const seen = new Set<string>(["/"]);
  const result: AppTab[] = [homeTab];
  for (const tab of tabs) {
    const key = tabIdentity(tab.path);
    if (key === "/" || seen.has(key)) {
      continue;
    }
    seen.add(key);
    result.push(tab);
  }
  return result;
}

function normalizeViewStates(value: unknown): Record<string, TabViewState> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return {};
  const result: Record<string, TabViewState> = {};
  for (const [tab, raw] of Object.entries(value)) {
    if (typeof raw !== "object" || raw === null || Array.isArray(raw)) continue;
    const candidate = raw as { scrollTop?: unknown; values?: unknown };
    const values: Record<string, string> = {};
    if (typeof candidate.values === "object" && candidate.values !== null) {
      for (const [key, item] of Object.entries(candidate.values)) {
        if (typeof item === "string") values[key] = item;
      }
    }
    const scrollTop =
      typeof candidate.scrollTop === "number" &&
      Number.isFinite(candidate.scrollTop) &&
      candidate.scrollTop >= 0
        ? candidate.scrollTop
        : undefined;
    result[tab] = { values, ...(scrollTop === undefined ? {} : { scrollTop }) };
  }
  return result;
}

export const useLayoutStore = create<LayoutState>()(
  persist(
    (set) => ({
      sidebarCollapsed: false,
      expandedGroups: {},
      setGroupExpanded: (group, expanded) =>
        set((state) => ({ expandedGroups: { ...state.expandedGroups, [group]: expanded } })),
      mobileNavigationOpen: false,
      theme: "system",
      tabs: [homeTab],
      taskStateFilter: "",
      viewStates: {},
      setSidebarCollapsed: (sidebarCollapsed) => set({ sidebarCollapsed }),
      toggleSidebar: () => set((state) => ({ sidebarCollapsed: !state.sidebarCollapsed })),
      setMobileNavigationOpen: (mobileNavigationOpen) => set({ mobileNavigationOpen }),
      setTheme: (theme) => set({ theme }),
      setTabValue: (tab, key, value) =>
        set((state) => ({
          viewStates: {
            ...state.viewStates,
            [tab]: {
              ...state.viewStates[tab],
              values: { ...(state.viewStates[tab]?.values ?? {}), [key]: value },
            },
          },
        })),
      setTabScroll: (tab, scrollTop) =>
        set((state) => ({
          viewStates: {
            ...state.viewStates,
            [tab]: {
              ...state.viewStates[tab],
              values: state.viewStates[tab]?.values ?? {},
              scrollTop: Math.max(0, Math.round(scrollTop)),
            },
          },
        })),
      setTaskStateFilter: (taskStateFilter) => set({ taskStateFilter }),
      openTab: (tab) =>
        set((state) => {
          const tabs = normalizeTabs(state.tabs);
          const key = tabIdentity(tab.path);
          if (key === "/") {
            return { tabs };
          }
          const existing = tabs.find((candidate) => tabIdentity(candidate.path) === key);
          if (existing !== undefined) {
            return existing.path === tab.path && existing.title === tab.title
              ? { tabs }
              : {
                  tabs: tabs.map((candidate) =>
                    tabIdentity(candidate.path) === key ? tab : candidate,
                  ),
                };
          }
          return { tabs: [...tabs, tab] };
        }),
      moveTab: (path, targetPath, side) =>
        set((state) => {
          const tabs = normalizeTabs(state.tabs);
          const from = tabs.findIndex((tab) => tabIdentity(tab.path) === tabIdentity(path));
          const to = tabs.findIndex((tab) => tabIdentity(tab.path) === tabIdentity(targetPath));
          const moving = tabs[from];
          if (!moving || from <= 0 || to <= 0 || from === to) return state;
          const destination = to - (from < to ? 1 : 0) + (side === "after" ? 1 : 0);
          if (destination === from) return state;
          tabs.splice(from, 1);
          tabs.splice(destination, 0, moving);
          return { tabs };
        }),
      closeTab: (path) =>
        set((state) => ({
          tabs: normalizeTabs(
            tabIdentity(path) === "/"
              ? state.tabs
              : state.tabs.filter((tab) => tabIdentity(tab.path) !== tabIdentity(path)),
          ),
        })),
      closeOtherTabs: (path) =>
        set((state) => ({
          tabs: normalizeTabs(
            state.tabs.filter((tab) => tabIdentity(tab.path) === tabIdentity(path)),
          ),
        })),
      closeAllTabs: () => set({ tabs: [homeTab] }),
    }),
    {
      name: "finintel-layout-v1",
      merge: (persistedState, currentState) => {
        const persisted = (persistedState ?? {}) as Partial<
          Pick<
            LayoutState,
            | "expandedGroups"
            | "sidebarCollapsed"
            | "theme"
            | "taskStateFilter"
            | "tabs"
            | "viewStates"
          >
        >;
        return {
          ...currentState,
          expandedGroups: persisted.expandedGroups ?? {},
          ...(persisted.sidebarCollapsed === undefined
            ? {}
            : { sidebarCollapsed: persisted.sidebarCollapsed }),
          ...(persisted.theme === undefined ? {} : { theme: persisted.theme }),
          ...(persisted.taskStateFilter === undefined
            ? {}
            : { taskStateFilter: persisted.taskStateFilter }),
          tabs: normalizeTabs(stringTabs(persisted.tabs)),
          viewStates: normalizeViewStates(persisted.viewStates),
        };
      },
      partialize: (state) => ({
        sidebarCollapsed: state.sidebarCollapsed,
        expandedGroups: state.expandedGroups,
        theme: state.theme,
        taskStateFilter: state.taskStateFilter,
        tabs: normalizeTabs(state.tabs),
        viewStates: state.viewStates,
      }),
    },
  ),
);

export function openedTabPath(path: string): string {
  const identity = tabIdentity(path);
  return (
    useLayoutStore.getState().tabs.find((tab) => tabIdentity(tab.path) === identity)?.path ?? path
  );
}
