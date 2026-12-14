import { create } from "zustand";
import { persist } from "zustand/middleware";

export type ThemePreference = "light" | "dark" | "system";

export interface AppTab {
  path: string;
  title: string;
}

interface LayoutState {
  sidebarCollapsed: boolean;
  mobileNavigationOpen: boolean;
  theme: ThemePreference;
  tabs: AppTab[];
  taskStateFilter: string;
  setSidebarCollapsed: (collapsed: boolean) => void;
  toggleSidebar: () => void;
  setMobileNavigationOpen: (open: boolean) => void;
  setTheme: (theme: ThemePreference) => void;
  setTaskStateFilter: (state: string) => void;
  openTab: (tab: AppTab) => void;
  closeTab: (path: string) => void;
  closeOtherTabs: (path: string) => void;
  closeAllTabs: () => void;
}

const homeTab: AppTab = { path: "/", title: "总览" };
const maxTabs = 12;

/**
 * Route pathnames are canonical tab identities.
 * Primary pages therefore keep one tab per route, while detail routes retain
 * their content ID and stay unique per opened object. Query strings are state
 * within a tab and never create another tab.
 */
export function tabIdentity(path: string): string {
  return path.split(/[?#]/, 1)[0] ?? path;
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
    if (result.length === maxTabs) {
      break;
    }
  }
  return result;
}

export const useLayoutStore = create<LayoutState>()(
  persist(
    (set) => ({
      sidebarCollapsed: false,
      mobileNavigationOpen: false,
      theme: "system",
      tabs: [homeTab],
      taskStateFilter: "",
      setSidebarCollapsed: (sidebarCollapsed) => set({ sidebarCollapsed }),
      toggleSidebar: () => set((state) => ({ sidebarCollapsed: !state.sidebarCollapsed })),
      setMobileNavigationOpen: (mobileNavigationOpen) => set({ mobileNavigationOpen }),
      setTheme: (theme) => set({ theme }),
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
          const nonHomeTabs = [...tabs.slice(1), tab].slice(-(maxTabs - 1));
          return { tabs: [homeTab, ...nonHomeTabs] };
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
          Pick<LayoutState, "sidebarCollapsed" | "theme" | "taskStateFilter" | "tabs">
        >;
        return {
          ...currentState,
          ...persisted,
          tabs: normalizeTabs(stringTabs(persisted.tabs)),
        };
      },
      partialize: (state) => ({
        sidebarCollapsed: state.sidebarCollapsed,
        theme: state.theme,
        taskStateFilter: state.taskStateFilter,
        tabs: normalizeTabs(state.tabs),
      }),
    },
  ),
);
