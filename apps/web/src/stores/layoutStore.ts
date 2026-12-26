import { create } from "zustand";
import { persist } from "zustand/middleware";

import { canReopenTab } from "./closedTabPath";
import { visibleNavigation, type NavigationGroup } from "../components/navigation";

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
  favoritePaths: string[];
  setFavoritePaths: (paths: string[]) => void;
  showPlanned: boolean;
  setShowPlanned: (showPlanned: boolean) => void;
  expandedGroups: Partial<Record<NavigationGroup, boolean>>;
  setGroupExpanded: (group: NavigationGroup, expanded: boolean) => void;
  mobileNavigationOpen: boolean;
  theme: ThemePreference;
  tabs: AppTab[];
  /** 最近激活的标签身份，最新一项在前；用于新标签定位和关闭当前标签后的回退。 */
  tabHistory: string[];
  /** 只在当前会话内存中保存路径，不保存标题、草稿或历史 state。 */
  closedPaths: string[];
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
  closeTab: (path: string, reason?: "invalid") => void;
  closeRightTabs: (path: string) => void;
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

function normalizeTabHistory(value: unknown, tabs: readonly AppTab[]): string[] {
  if (!Array.isArray(value)) return [];
  const available = new Set(tabs.map((tab) => tabIdentity(tab.path)));
  const seen = new Set<string>();
  return value.flatMap((item) => {
    if (typeof item !== "string" || !item.startsWith("/") || item.startsWith("//")) return [];
    const identity = tabIdentity(item);
    if (!available.has(identity) || seen.has(identity)) return [];
    seen.add(identity);
    return [identity];
  });
}

function rememberTab(history: readonly string[], path: string): string[] {
  const identity = tabIdentity(path);
  return [identity, ...history.filter((item) => item !== identity)];
}

function favoritePaths(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const available = new Set(visibleNavigation(false).map((item) => item.path));
  return [...new Set(value)].filter(
    (path): path is string => typeof path === "string" && available.has(path),
  );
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

function afterClosing(state: LayoutState, keep: AppTab[], invalidPath?: string) {
  const tabs = normalizeTabs(keep);
  const tabHistory = normalizeTabHistory(state.tabHistory, tabs);
  if (invalidPath !== undefined) {
    return {
      tabs,
      tabHistory,
      closedPaths: state.closedPaths.filter(
        (path) => tabIdentity(path) !== tabIdentity(invalidPath),
      ),
    };
  }

  // 批量关闭先找回最近使用的标签，其余按从右到左恢复。
  const remaining = new Set(tabs.map((tab) => tabIdentity(tab.path)));
  const removed = new Map(state.tabs.map((tab) => [tabIdentity(tab.path), tab.path]));
  const order = new Set([...state.tabHistory, ...Array.from(removed.keys()).reverse()]);
  const closedPaths: string[] = [];
  for (const identity of order) {
    const path = removed.get(identity);
    if (path && !remaining.has(identity) && canReopenTab(path)) closedPaths.push(path);
    if (closedPaths.length === 20) break;
  }
  return { tabs, tabHistory, closedPaths: [...closedPaths, ...state.closedPaths].slice(0, 20) };
}

export const useLayoutStore = create<LayoutState>()(
  persist(
    (set) => ({
      sidebarCollapsed: false,
      showPlanned: false,
      favoritePaths: [],
      setFavoritePaths: (paths) => set({ favoritePaths: favoritePaths(paths) }),
      setShowPlanned: (showPlanned) => set({ showPlanned }),
      expandedGroups: {},
      setGroupExpanded: (group, expanded) =>
        set((state) => ({ expandedGroups: { ...state.expandedGroups, [group]: expanded } })),
      mobileNavigationOpen: false,
      theme: "system",
      tabs: [homeTab],
      tabHistory: [],
      closedPaths: [],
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
          const currentHistory = normalizeTabHistory(state.tabHistory, tabs);
          const key = tabIdentity(tab.path);
          const tabHistory = rememberTab(currentHistory, key);
          if (key === "/") {
            return { tabs, tabHistory };
          }
          const existing = tabs.find((candidate) => tabIdentity(candidate.path) === key);
          if (existing !== undefined) {
            return existing.path === tab.path && existing.title === tab.title
              ? { tabs, tabHistory }
              : {
                  tabs: tabs.map((candidate) =>
                    tabIdentity(candidate.path) === key ? tab : candidate,
                  ),
                  tabHistory,
                };
          }
          const afterCurrent = currentHistory.length
            ? tabs.findIndex((candidate) => tabIdentity(candidate.path) === currentHistory[0])
            : tabs.length - 1;
          const nextTabs = [...tabs];
          nextTabs.splice(afterCurrent + 1, 0, tab);
          return {
            tabs: nextTabs,
            tabHistory,
            closedPaths: state.closedPaths.filter((path) => tabIdentity(path) !== key),
          };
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
      closeTab: (path, reason) =>
        set((state) =>
          afterClosing(
            state,
            state.tabs.filter((tab) => tabIdentity(tab.path) !== tabIdentity(path)),
            reason === "invalid" ? path : undefined,
          ),
        ),
      closeRightTabs: (path) =>
        set((state) => {
          const index = state.tabs.findIndex((tab) => tabIdentity(tab.path) === tabIdentity(path));
          return index < 0 ? state : afterClosing(state, state.tabs.slice(0, index + 1));
        }),
      closeOtherTabs: (path) =>
        set((state) =>
          afterClosing(
            state,
            state.tabs.filter((tab) => tabIdentity(tab.path) === tabIdentity(path)),
          ),
        ),
      closeAllTabs: () => set((state) => ({ ...afterClosing(state, [homeTab]), tabHistory: [] })),
    }),
    {
      name: "finintel-layout-v1",
      merge: (persistedState, currentState) => {
        const persisted = (persistedState ?? {}) as Partial<
          Pick<
            LayoutState,
            | "expandedGroups"
            | "showPlanned"
            | "favoritePaths"
            | "sidebarCollapsed"
            | "theme"
            | "taskStateFilter"
            | "tabHistory"
            | "tabs"
            | "viewStates"
          >
        >;
        const tabs = normalizeTabs(stringTabs(persisted.tabs));
        return {
          ...currentState,
          closedPaths: [],
          favoritePaths: favoritePaths(persisted.favoritePaths),
          showPlanned: persisted.showPlanned === true,
          expandedGroups: persisted.expandedGroups ?? {},
          ...(persisted.sidebarCollapsed === undefined
            ? {}
            : { sidebarCollapsed: persisted.sidebarCollapsed }),
          ...(persisted.theme === undefined ? {} : { theme: persisted.theme }),
          ...(persisted.taskStateFilter === undefined
            ? {}
            : { taskStateFilter: persisted.taskStateFilter }),
          tabs,
          tabHistory: normalizeTabHistory(persisted.tabHistory, tabs),
          viewStates: normalizeViewStates(persisted.viewStates),
        };
      },
      partialize: (state) => ({
        sidebarCollapsed: state.sidebarCollapsed,
        showPlanned: state.showPlanned,
        favoritePaths: state.favoritePaths,
        expandedGroups: state.expandedGroups,
        theme: state.theme,
        taskStateFilter: state.taskStateFilter,
        tabs: normalizeTabs(state.tabs),
        tabHistory: normalizeTabHistory(state.tabHistory, normalizeTabs(state.tabs)),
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

/** 关闭当前标签后调用：优先回到仍存在的最近标签，否则选择最右侧普通标签。 */
export function tabPathAfterClosingActive(): string {
  const { tabs, tabHistory } = useLayoutStore.getState();
  for (const identity of tabHistory) {
    const tab = tabs.find((candidate) => tabIdentity(candidate.path) === identity);
    if (tab) return tab.path;
  }
  return [...tabs].reverse().find((tab) => tabIdentity(tab.path) !== "/")?.path ?? "/";
}
