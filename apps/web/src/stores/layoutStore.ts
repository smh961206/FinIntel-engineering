import { create } from "zustand";
import { persist } from "zustand/middleware";

import { canReopenTab } from "./closedTabPath";
import { visibleNavigation, type NavigationGroup } from "../components/navigation";

export type ThemePreference = "light" | "dark" | "system";

export interface AppTab {
  path: string;
  title: string;
  pinned?: boolean;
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
  closedPinnedPaths: string[];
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
  openBackgroundTab: (tab: AppTab) => void;
  toggleTabPin: (path: string) => void;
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

export function isPinnedTab(tab: AppTab): boolean {
  return tab.path === "/" || tab.pinned === true;
}

type CloseScope = "others" | "right" | "all";

/** 菜单可用性、草稿确认和实际关闭必须使用同一组标签。 */
export function tabsToClose(tabs: readonly AppTab[], scope: CloseScope, path?: string): AppTab[] {
  if (scope === "all") return tabs.filter((tab) => !isPinnedTab(tab));
  if (!path) return [];
  const key = tabIdentity(path);
  const index = tabs.findIndex((tab) => tabIdentity(tab.path) === key);
  if (index < 0) return [];
  return tabs.filter(
    (tab, i) => !isPinnedTab(tab) && (scope === "right" ? i > index : i !== index),
  );
}

function canPersistPath(path: unknown): path is string {
  return typeof path === "string" && (path === "/" || canReopenTab(path));
}

function restorableTabs(value: unknown): AppTab[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((item) => {
    if (typeof item !== "object" || item === null) {
      return [];
    }
    const candidate = item as { path?: unknown; title?: unknown; pinned?: unknown };
    if (!canPersistPath(candidate.path) || typeof candidate.title !== "string") {
      return [];
    }
    return [
      {
        path: candidate.path,
        title: candidate.title,
        ...(candidate.pinned === true ? { pinned: true } : {}),
      },
    ];
  });
}

function normalizeTabs(tabs: readonly AppTab[]): AppTab[] {
  const seen = new Set<string>(["/"]);
  const pinned: AppTab[] = [homeTab];
  const regular: AppTab[] = [];
  for (const tab of tabs) {
    const key = tabIdentity(tab.path);
    if (key === "/" || seen.has(key)) {
      continue;
    }
    seen.add(key);
    if (isPinnedTab(tab)) pinned.push(tab);
    else regular.push(tab);
  }
  return pinned.concat(regular);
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
    // 视图偏好按规范身份独立保存，已关闭标签的筛选和阅读位置仍可复用。
    if (!canPersistPath(tab) || tab !== tabIdentity(tab)) continue;
    if (typeof raw !== "object" || raw === null || Array.isArray(raw)) continue;
    const candidate = raw as { scrollTop?: unknown; values?: unknown };
    const values: Record<string, string> = {};
    if (typeof candidate.values === "object" && candidate.values !== null) {
      for (const [key, item] of Object.entries(candidate.values)) {
        // 编译样本只随当前工作区在内存中恢复，不写入本地存储。
        if (key !== "prompt-preview-input" && typeof item === "string") values[key] = item;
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

function persistedWorkspace(
  state: Partial<Pick<LayoutState, "tabs" | "tabHistory" | "viewStates" | "favoritePaths">>,
) {
  // 写入和恢复都先校验完整地址，再按身份去重，避免剥掉来源后扩大查询范围。
  const tabs = normalizeTabs(restorableTabs(state.tabs));
  const history = Array.isArray(state.tabHistory) ? state.tabHistory.filter(canPersistPath) : [];
  return {
    tabs,
    tabHistory: normalizeTabHistory(history, tabs),
    viewStates: normalizeViewStates(state.viewStates),
    favoritePaths: favoritePaths(state.favoritePaths),
  };
}

function openWorkspaceTab(state: LayoutState, tab: AppTab, background: boolean) {
  if (background && !canReopenTab(tab.path)) return state;
  const tabs = normalizeTabs(state.tabs);
  const key = tabIdentity(tab.path);
  const index = tabs.findIndex((candidate) => tabIdentity(candidate.path) === key);
  const existing = tabs[index];
  if (background && existing) return state;

  const history = normalizeTabHistory(state.tabHistory, tabs);
  const tabHistory = background ? history : rememberTab(history, key);
  if (existing) {
    // 路由变化只替换地址和标题，不覆盖用户的固定偏好。
    if (key !== "/") tabs[index] = { ...existing, path: tab.path, title: tab.title };
    return { tabs, tabHistory };
  }

  const closedPaths = state.closedPaths.filter((path) => tabIdentity(path) !== key);
  const pinned = state.closedPinnedPaths.some((path) => tabIdentity(path) === key);
  const firstRegular = tabs.findIndex((item) => !isPinnedTab(item));
  const boundary = firstRegular < 0 ? tabs.length : firstRegular;
  const afterCurrent = history.length
    ? tabs.findIndex((item) => tabIdentity(item.path) === history[0]) + 1
    : tabs.length;
  // 来源在固定区时，普通页面从第一个非固定位置开始插入。
  const insertAt = pinned ? boundary : Math.max(boundary, afterCurrent);
  tabs.splice(insertAt, 0, {
    path: tab.path,
    title: tab.title,
    ...(pinned ? { pinned: true } : {}),
  });
  return {
    tabs,
    tabHistory,
    closedPaths,
    closedPinnedPaths: state.closedPinnedPaths.filter((path) => closedPaths.includes(path)),
  };
}

function closeBatch(state: LayoutState, scope: CloseScope, path?: string) {
  const closing = new Set(tabsToClose(state.tabs, scope, path));
  if (!closing.size) return state;
  const next = afterClosing(
    state,
    state.tabs.filter((tab) => !closing.has(tab)),
  );
  if (scope === "all" && next.tabs.length === 1) next.tabHistory = [];
  return next;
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
      closedPinnedPaths: state.closedPinnedPaths.filter(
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
  const recent = [...closedPaths, ...state.closedPaths].slice(0, 20);
  const pinned = new Set([
    ...state.closedPinnedPaths,
    ...state.tabs.filter(isPinnedTab).map((tab) => tab.path),
  ]);
  return {
    tabs,
    tabHistory,
    closedPaths: recent,
    closedPinnedPaths: recent.filter((path) => pinned.has(path)),
  };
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
      closedPinnedPaths: [],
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
      openTab: (tab) => set((state) => openWorkspaceTab(state, tab, false)),
      openBackgroundTab: (tab) => set((state) => openWorkspaceTab(state, tab, true)),
      toggleTabPin: (path) =>
        set((state) => {
          const key = tabIdentity(path);
          const tabs = normalizeTabs(state.tabs);
          const index = tabs.findIndex((tab) => tabIdentity(tab.path) === key);
          const tab = tabs[index];
          if (!tab || index === 0) return state;
          tabs[index] = isPinnedTab(tab)
            ? { path: tab.path, title: tab.title }
            : { ...tab, pinned: true };
          return { tabs: normalizeTabs(tabs) };
        }),
      moveTab: (path, targetPath, side) =>
        set((state) => {
          const tabs = normalizeTabs(state.tabs);
          const from = tabs.findIndex((tab) => tabIdentity(tab.path) === tabIdentity(path));
          const to = tabs.findIndex((tab) => tabIdentity(tab.path) === tabIdentity(targetPath));
          const moving = tabs[from];
          const target = tabs[to];
          if (
            !moving ||
            !target ||
            from <= 0 ||
            to <= 0 ||
            from === to ||
            isPinnedTab(moving) !== isPinnedTab(target)
          )
            return state;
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
      closeRightTabs: (path) => set((state) => closeBatch(state, "right", path)),
      closeOtherTabs: (path) => set((state) => closeBatch(state, "others", path)),
      closeAllTabs: () => set((state) => closeBatch(state, "all")),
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
        return {
          ...currentState,
          closedPaths: [],
          closedPinnedPaths: [],
          ...persistedWorkspace(persisted),
          showPlanned: persisted.showPlanned === true,
          expandedGroups: persisted.expandedGroups ?? {},
          ...(persisted.sidebarCollapsed === undefined
            ? {}
            : { sidebarCollapsed: persisted.sidebarCollapsed }),
          ...(persisted.theme === undefined ? {} : { theme: persisted.theme }),
          ...(persisted.taskStateFilter === undefined
            ? {}
            : { taskStateFilter: persisted.taskStateFilter }),
        };
      },
      partialize: (state) => ({
        sidebarCollapsed: state.sidebarCollapsed,
        showPlanned: state.showPlanned,
        expandedGroups: state.expandedGroups,
        theme: state.theme,
        taskStateFilter: state.taskStateFilter,
        ...persistedWorkspace(state),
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
