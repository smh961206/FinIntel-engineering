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
  setSidebarCollapsed: (collapsed: boolean) => void;
  toggleSidebar: () => void;
  setMobileNavigationOpen: (open: boolean) => void;
  setTheme: (theme: ThemePreference) => void;
  openTab: (tab: AppTab) => void;
  closeTab: (path: string) => void;
  closeOtherTabs: (path: string) => void;
}

const homeTab: AppTab = { path: "/", title: "总览" };

export const useLayoutStore = create<LayoutState>()(
  persist(
    (set) => ({
      sidebarCollapsed: false,
      mobileNavigationOpen: false,
      theme: "system",
      tabs: [homeTab],
      setSidebarCollapsed: (sidebarCollapsed) => set({ sidebarCollapsed }),
      toggleSidebar: () => set((state) => ({ sidebarCollapsed: !state.sidebarCollapsed })),
      setMobileNavigationOpen: (mobileNavigationOpen) => set({ mobileNavigationOpen }),
      setTheme: (theme) => set({ theme }),
      openTab: (tab) =>
        set((state) => {
          const existing = state.tabs.find((candidate) => candidate.path === tab.path);
          if (existing !== undefined) {
            return existing.title === tab.title
              ? state
              : {
                  tabs: state.tabs.map((candidate) =>
                    candidate.path === tab.path ? tab : candidate,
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
        tabs: state.tabs.filter((tab) => !tab.path.includes("?") || tab.path === "/"),
      }),
    },
  ),
);
