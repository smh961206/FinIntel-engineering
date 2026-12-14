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
}

const homeTab: AppTab = { path: "/", title: "总览" };
const routeKey = (path: string): string => path.split("?")[0] ?? path;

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
          const existing = state.tabs.find(
            (candidate) => routeKey(candidate.path) === routeKey(tab.path),
          );
          if (existing !== undefined) {
            return existing.path === tab.path && existing.title === tab.title
              ? state
              : {
                  tabs: state.tabs.map((candidate) =>
                    routeKey(candidate.path) === routeKey(tab.path) ? tab : candidate,
                  ),
                };
          }
          return { tabs: [...state.tabs, tab].slice(-12) };
        }),
      closeTab: (path) =>
        set((state) => ({
          tabs: path === "/" ? state.tabs : state.tabs.filter((tab) => tab.path !== path),
        })),
      closeOtherTabs: (path) =>
        set((state) => ({
          tabs: state.tabs.filter((tab) => tab.path === "/" || tab.path === path),
        })),
    }),
    {
      name: "finintel-layout-v1",
      partialize: (state) => ({
        sidebarCollapsed: state.sidebarCollapsed,
        theme: state.theme,
        taskStateFilter: state.taskStateFilter,
        tabs: state.tabs.filter((tab) => tab.path.startsWith("/") && !tab.path.startsWith("//")),
      }),
    },
  ),
);
