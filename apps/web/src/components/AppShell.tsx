import { isComposingKey } from "../lib/isComposingKey";
import { pendingDrafts } from "../stores/drafts";
import { Skeleton } from "./ui/skeleton";
import { PageLoading } from "./Loading";
import { ServiceDetails } from "./ServiceDetails";
import { RealtimeStatus } from "./RealtimeStatus";
import { NotificationBell } from "./NotificationBell";
import { NotificationHealthProvider } from "../lib/useNotificationHealth";
import type { ServiceState } from "../lib/systemStatus";
import { queryOptions, useIsMutating, useQueries, useQuery } from "@tanstack/react-query";
import {
  Undo2,
  TriangleAlert,
  ListChecks,
  WalletCards,
  ChevronLeft,
  ChevronRight,
  Command,
  LogOut,
  Map as MapIcon,
  Menu,
  Monitor,
  Moon,
  Pin,
  Plus,
  Search,
  Sun,
  X,
} from "lucide-react";
import {
  Suspense,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type DragEvent as ReactDragEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";
import { Link, useLocation, useNavigate, useOutlet } from "react-router-dom";

import { queryKeys } from "../api/queryKeys";
import { creatorDetail, readCreator } from "../api/creators";
import { getLive } from "../api/live";
import { getTask } from "../api/tasks";
import { isProblemError } from "../api/client";
import { getHealth, getSnapshot, runtimeMode, type Health, type Snapshot } from "../api/session";
import { useSession } from "../session/SessionProvider";
import { useSseCoordinator } from "../sse/SseCoordinator";
import {
  openedTabPath,
  isPinnedTab,
  tabsToClose,
  tabIdentity,
  tabPathAfterClosingActive,
  useLayoutStore,
  type AppTab,
  type ThemePreference,
} from "../stores/layoutStore";
import { liveTabTitle } from "../pages/live/sessionTitle";
import { useWorkspacePlayback, WorkspacePlaybackContext } from "../pages/live/workspacePlayback";
import { restoreWorkspaceScroll } from "./workspaceScroll";
import { comparisonLabel, useComparison } from "./useComparison";
import { WorkspaceComparison } from "./WorkspaceComparison";
import { taskTitle } from "../pages/taskPresentation";
import { root as creatorRoot } from "../pages/creatorConfig";
import { cn, formatMoney } from "../lib/utils";
import { periodUsage } from "../lib/usage";
import { DouyinVerification } from "./DouyinVerification";
import { NavigationFavorites } from "./NavigationFavorites";
import { CommandPalette } from "./CommandPalette";
import {
  navigationAvailable,
  navigationItemForPath,
  navigationGroups,
  visibleNavigation,
  navigationLabelForPath,
} from "./navigation";
import { PlatformAuthContext, type AuthPanel } from "./platformAuthContext";
import { ConfigReadinessStatus } from "./ConfigReadinessStatus";
import { PlatformAuthStatus } from "./PlatformAuthStatus";
import { TabSwitcher } from "./TabSwitcher";
import { TabContextMenu } from "./TabContextMenu";
import { Button } from "./ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogSheetContent,
  DialogTitle,
} from "./ui/dialog";
import { TabIdentityContext } from "../stores/tabState";

function ThemeButton({
  preference,
  value,
  label,
  icon: Icon,
}: {
  preference: ThemePreference;
  value: ThemePreference;
  label: string;
  icon: typeof Sun;
}) {
  const setTheme = useLayoutStore((state) => state.setTheme);
  return (
    <Button
      type="button"
      variant="ghost"
      size="iconCompact"
      aria-label={label}
      title={label}
      aria-pressed={preference === value}
      className={cn(
        "min-w-0",
        preference === value
          ? "size-7 border-border bg-surface text-accent shadow-sm"
          : "size-7 border-transparent text-muted hover:bg-surface/70 hover:text-ink",
      )}
      onClick={() => setTheme(value)}
    >
      <Icon aria-hidden="true" />
    </Button>
  );
}

function ThemeControls() {
  const preference = useLayoutStore((state) => state.theme);
  return (
    <div
      role="group"
      aria-label="界面主题"
      className="flex items-center rounded-[8px] bg-surface-muted p-0.5"
    >
      <ThemeButton preference={preference} value="light" label="浅色主题" icon={Sun} />
      <ThemeButton preference={preference} value="dark" label="深色主题" icon={Moon} />
      <ThemeButton preference={preference} value="system" label="跟随系统主题" icon={Monitor} />
    </div>
  );
}

function SidebarNavigation({ mobile = false }: { mobile?: boolean }) {
  const location = useLocation();
  const pathname = tabIdentity(location.pathname);
  const navigate = useNavigate();
  const collapsed = useLayoutStore((state) => state.sidebarCollapsed);
  const setMobileNavigationOpen = useLayoutStore((state) => state.setMobileNavigationOpen);
  const showPlanned = useLayoutStore((state) => state.showPlanned);
  const setShowPlanned = useLayoutStore((state) => state.setShowPlanned);
  const entries = visibleNavigation(showPlanned);
  const paths = useLayoutStore((state) => state.favoritePaths);
  const favorites = paths.flatMap((path) => entries.filter((item) => item.path === path));
  const [selectedPath, selectFavorite] = useState<string | null>(null);
  const groups = ["常用", ...navigationGroups] as const;
  const expandedGroups = useLayoutStore((state) => state.expandedGroups);
  const setGroupExpanded = useLayoutStore((state) => state.setGroupExpanded);
  const isCollapsed = mobile ? false : collapsed;

  return (
    <nav
      aria-label="主导航"
      className={cn("fi-navigation app-scrollbar px-2 py-3", !mobile && "h-full overflow-y-auto")}
    >
      <NavigationFavorites
        collapsed={isCollapsed}
        favorites={favorites}
        selectedPath={selectedPath}
        onSelect={selectFavorite}
      />
      {groups.map((group) => {
        const items =
          group === "常用"
            ? favorites
            : entries.filter((item) => item.group === group && !paths.includes(item.path));
        if (!items.length) return null;
        const activeItem = items.find(
          (item) => pathname === item.path || pathname.startsWith(item.path + "/"),
        );
        const expanded =
          group === "常用" ||
          (expandedGroups[group] ??
            (Boolean(activeItem) || items.some((item) => navigationAvailable(item.path))));
        return (
          <div key={group} className="mb-3">
            {!isCollapsed && group !== "常用" ? (
              <button
                type="button"
                aria-expanded={expanded}
                onClick={() => setGroupExpanded(group, !expanded)}
                className={cn(
                  "mb-1 flex h-7 w-full items-center justify-between rounded-[6px] px-2 text-xs font-medium tracking-[0.08em] transition-colors hover:bg-surface-muted hover:text-ink",
                  !expanded && activeItem ? "text-accent" : "text-muted",
                )}
              >
                {group}
                <ChevronRight
                  aria-hidden="true"
                  className={cn("size-3.5 transition-transform", expanded && "rotate-90")}
                />
              </button>
            ) : null}
            <ul aria-label={group} hidden={!isCollapsed && !expanded} className="space-y-0.5">
              {items.map((item) => {
                const Icon = item.icon;
                const available = navigationAvailable(item.path);
                const active = item === activeItem;
                return (
                  <li key={item.path}>
                    <button
                      type="button"
                      title={
                        !available
                          ? item.title + "（尚未接入）"
                          : isCollapsed
                            ? item.title
                            : undefined
                      }
                      aria-label={item.title}
                      onContextMenu={(event) => {
                        if (!available) return;
                        event.preventDefault();
                        selectFavorite(item.path);
                      }}
                      aria-description={available ? undefined : "尚未接入"}
                      data-availability={available ? "available" : "planned"}
                      aria-current={active ? "page" : undefined}
                      onClick={() => {
                        void navigate(openedTabPath(item.path));
                        setMobileNavigationOpen(false);
                      }}
                      className={cn(
                        "flex h-9 w-full items-center gap-2.5 rounded-[6px] px-2 text-left text-sm transition-colors duration-150 ease-out",
                        active
                          ? "bg-accent-soft font-medium text-accent"
                          : available
                            ? "text-secondary hover:bg-surface-muted hover:text-ink"
                            : "text-muted hover:bg-surface-muted hover:text-secondary",
                        isCollapsed && "justify-center px-0",
                      )}
                    >
                      <Icon aria-hidden="true" className="size-4 shrink-0" />
                      {!isCollapsed ? (
                        <>
                          <span className="truncate">{item.title}</span>
                          {!available ? (
                            <span
                              aria-hidden="true"
                              className="ml-auto shrink-0 text-[11px] text-muted"
                            >
                              规划中
                            </span>
                          ) : null}
                        </>
                      ) : null}
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        );
      })}
      <Button
        variant="ghost"
        size="compact"
        aria-label="显示规划中页面"
        aria-pressed={showPlanned}
        title={showPlanned ? "在导航和搜索中隐藏规划页面" : "在导航和搜索中显示规划页面"}
        className={cn(
          "w-full border-t-border text-muted aria-pressed:bg-accent-soft aria-pressed:text-accent",
          !isCollapsed && "justify-start",
        )}
        onClick={() => setShowPlanned(!showPlanned)}
      >
        <MapIcon aria-hidden />
        {!isCollapsed && "显示规划中页面"}
      </Button>
    </nav>
  );
}

function revealTab(button: Element | null | undefined) {
  const tab = button?.closest<HTMLElement>("[data-sort-tab]");
  const list = tab?.parentElement;
  const home = list?.firstElementChild;
  if (!tab || !list || !home || tab === home) return;

  const bounds = list.getBoundingClientRect();
  const left = Math.max(bounds.left, home.getBoundingClientRect().right);
  const rect = tab.getBoundingClientRect();
  if (rect.left < left) list.scrollLeft += rect.left - left;
  else if (rect.right > bounds.right)
    list.scrollLeft += Math.min(rect.right - bounds.right, rect.left - left);
}

function AppTabs({
  onSearch,
  compare,
}: {
  onSearch: () => void;
  compare: ((path: string) => void) | undefined;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const tabs = useLayoutStore((state) => state.tabs);
  const viewStates = useLayoutStore((state) => state.viewStates);
  const moveTab = useLayoutStore((state) => state.moveTab);
  const closeTab = useLayoutStore((state) => state.closeTab);
  const recentlyClosed = useLayoutStore((state) => state.closedPaths[0]);
  const toggleTabPin = useLayoutStore((state) => state.toggleTabPin);
  const closeRightTabs = useLayoutStore((state) => state.closeRightTabs);
  const closeOtherTabs = useLayoutStore((state) => state.closeOtherTabs);
  const closeAllTabs = useLayoutStore((state) => state.closeAllTabs);
  const [tabMenu, setTabMenu] = useState<{
    tab: AppTab;
    x: number;
    y: number;
  } | null>(null);
  const [promptOnly, setPromptOnly] = useState(false);
  useEffect(() => {
    function warn(event: BeforeUnloadEvent) {
      const { tabs, viewStates } = useLayoutStore.getState();
      if (tabs.some((tab) => pendingDrafts(viewStates[tabIdentity(tab.path)]).length))
        event.preventDefault();
    }
    window.addEventListener("beforeunload", warn);
    return () => {
      window.removeEventListener("beforeunload", warn);
      // 会话失效或退出时外壳卸载，下一次登录不继承关闭记录。
      if (useLayoutStore.getState().closedPaths.length)
        useLayoutStore.setState({ closedPaths: [], closedPinnedPaths: [] });
    };
  }, []);
  const [pendingTabClose, setPendingTabClose] = useState<(() => void) | null>(null);
  const savingDraft = useIsMutating({ mutationKey: ["save-draft"] }) > 0;
  const savingPrompt = useIsMutating({ mutationKey: ["prompt-draft-save"] }) > 0;
  const [draggedTab, setDraggedTab] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<{ path: string; side: "before" | "after" } | null>(
    null,
  );
  const tabList = useRef<HTMLDivElement>(null);
  const currentPath = `${location.pathname}${location.search}`;
  const currentIdentity = tabIdentity(currentPath);
  const liveTabs = tabs.flatMap((tab) => {
    const id = /^\/live\/([^/]+)$/.exec(tabIdentity(tab.path))?.[1];
    return id ? [{ path: tab.path, id }] : [];
  });
  // 直播和任务详情在挂载时必须重新核验。当前标签只订阅标题，避免在路由加载时抢先读一次。
  // 恢复的后台标签仍补读缺失的会话或尚未取得标题的活跃场次。
  const liveDetails = useQueries({
    queries: liveTabs.map(({ id, path }) =>
      queryOptions({
        queryKey: ["live", "detail", id],
        queryFn: ({ signal }) => getLive(id, signal),
        enabled: (query) =>
          tabIdentity(path) !== currentIdentity &&
          query.state.error === null &&
          (!query.state.data ||
            (!query.state.data.title &&
              ["ACTIVE", "SUSPECT_END"].includes(query.state.data.session_state))),
        refetchOnWindowFocus: false,
      }),
    ),
  });
  const liveByPath = new Map(liveTabs.map((tab, index) => [tab.path, liveDetails[index]?.data]));
  const creatorTabs = tabs.flatMap((tab) => {
    const id = /^\/creators\/([^/]+)$/.exec(tabIdentity(tab.path))?.[1];
    return id ? [{ path: tab.path, id }] : [];
  });
  const creatorDetails = useQueries({
    queries: creatorTabs.map(({ id }) =>
      queryOptions({
        queryKey: [...creatorRoot, "detail", id],
        queryFn: ({ signal }) => creatorDetail(id, signal),
        select: (detail) => detail.creator,
        enabled: (query) => !isProblemError(query.state.error) || query.state.error.status !== 404,
        refetchOnWindowFocus: false,
      }),
    ),
  });
  const creatorByPath = new Map(
    creatorTabs.map((tab, index) => {
      const creator = creatorDetails[index]?.data;
      return [tab.path, creator?.id === tab.id ? creator : undefined];
    }),
  );
  const glossaryTabs = tabs.flatMap((tab) => {
    const identity = tabIdentity(tab.path);
    if (identity !== "/glossary" && !identity.startsWith("/glossary/")) return [];
    const raw = viewStates[identity]?.values["glossary-owner"];
    let stored: string | null | undefined;
    if (raw !== undefined) {
      try {
        const parsed: unknown = JSON.parse(raw);
        stored = typeof parsed === "string" || parsed === null ? parsed : undefined;
      } catch {
        stored = undefined;
      }
    }
    const id = stored ?? /^\/glossary\/([^/]+)$/.exec(identity)?.[1];
    return id ? [{ path: tab.path, id }] : [];
  });
  const glossaryOwners = useQueries({
    queries: glossaryTabs.map(({ id }) =>
      queryOptions({
        queryKey: [...creatorRoot, "glossary-owner", id],
        queryFn: ({ signal }) => readCreator(id, signal),
        enabled: (query) => !isProblemError(query.state.error) || query.state.error.status !== 404,
        refetchOnWindowFocus: false,
      }),
    ),
  });
  const glossaryByPath = new Map(
    glossaryTabs.map((tab, index) => {
      const creator = glossaryOwners[index]?.data;
      return [tab.path, creator?.id === tab.id ? creator : undefined];
    }),
  );
  const taskTabs = tabs.flatMap((tab) => {
    const id = /^\/tasks\/([^/]+)$/.exec(tabIdentity(tab.path))?.[1];
    return id ? [{ path: tab.path, id }] : [];
  });
  const taskDetails = useQueries({
    queries: taskTabs.map(({ id, path }) =>
      queryOptions({
        queryKey: queryKeys.task(id),
        queryFn: ({ signal }) => getTask(id, signal),
        enabled: (query) =>
          tabIdentity(path) !== currentIdentity &&
          query.state.data === undefined &&
          query.state.error === null,
        refetchOnWindowFocus: false,
      }),
    ),
  });
  const taskByPath = new Map(
    taskTabs.map((tab, index) => {
      const task = taskDetails[index]?.data;
      return [tab.path, task?.id === tab.id ? task : undefined];
    }),
  );

  useEffect(() => {
    setTabMenu(null);
  }, [currentPath]);

  useEffect(() => {
    const frame = window.requestAnimationFrame(() => {
      revealTab(tabList.current?.querySelector('[role="tab"][aria-selected="true"]'));
    });
    return () => window.cancelAnimationFrame(frame);
  }, [currentPath, location.key, tabs.length]);

  useLayoutEffect(() => {
    const list = tabList.current;
    if (!list) return;
    // 横向触控板手势、Shift 滚轮和页面缩放交给浏览器。
    function wheel(event: WheelEvent) {
      if (
        !list ||
        event.ctrlKey ||
        event.metaKey ||
        event.shiftKey ||
        Math.abs(event.deltaX) >= Math.abs(event.deltaY) ||
        list.scrollWidth <= list.clientWidth
      )
        return;
      const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? list.clientWidth : 1;
      event.preventDefault();
      list.scrollLeft += event.deltaY * unit;
    }
    list.addEventListener("wheel", wheel, { passive: false });
    return () => list.removeEventListener("wheel", wheel);
  }, []);

  useLayoutEffect(() => {
    const list = tabList.current;
    const home = list?.firstElementChild;
    if (!list || !home || typeof ResizeObserver === "undefined") return;

    // 总览固定在左侧。剩余宽度按完整标签分配，长详情可以占两格。
    const activeTab = list
      .querySelector('[aria-selected="true"]')
      ?.closest<HTMLElement>("[data-sort-tab]");
    let width = 0;
    let slots = 0;
    const resize = () => {
      const available = list.clientWidth - home.getBoundingClientRect().width;
      if (available <= 0) return;
      slots = Math.max(1, Math.floor(available / 140));
      width = available / slots;
      list.style.setProperty("--tab-width", `${width}px`);
      list.style.setProperty("--detail-width", `${(slots >= 3 ? 2 : 1) * width}px`);
      revealTab(list.querySelector('[role="tab"][aria-selected="true"]'));
    };
    const observer = new ResizeObserver(resize);
    observer.observe(list);
    observer.observe(home);
    if (activeTab) observer.observe(activeTab);
    resize();

    // 连续滚动中保持跟手，停稳后才对齐，避免两端各露半个图标。
    let timer = 0;
    let lastStop = list.scrollLeft;
    const align = () => {
      window.clearTimeout(timer);
      if (
        !width ||
        list.scrollLeft <= 0 ||
        list.scrollLeft >= list.scrollWidth - list.clientWidth
      ) {
        lastStop = list.scrollLeft;
        return;
      }
      timer = window.setTimeout(() => {
        const offset = list.scrollLeft;
        const direction = Math.sign(offset - lastStop);
        let slot = Math.round(offset / width);
        // 鼠标单格滚轮也能前进，不能每次又回到原处。
        if (Math.abs(slot * width - lastStop) < 1 && Math.abs(offset - lastStop) > 12) {
          slot += direction;
        }
        // 两格宽的详情不能从中间截断。
        if (activeTab && activeTab.offsetWidth > width + 1) {
          const middle = Math.round((activeTab.offsetLeft - home.clientWidth) / width) + 1;
          if (slot === middle || slot + slots === middle) slot += direction;
        }
        list.scrollLeft = slot * width;
        lastStop = list.scrollLeft;
      }, 140);
    };
    list.addEventListener("scroll", align);
    return () => {
      observer.disconnect();
      list.removeEventListener("scroll", align);
      window.clearTimeout(timer);
    };
  }, [currentIdentity]);

  // 关闭、恢复、排序后才轮到下一帧。此时用户可能已打开新的菜单或对话框。
  function overlayHasFocus() {
    return document.activeElement?.closest('[role="dialog"], [role="menu"]');
  }

  function focusCurrentTab() {
    window.requestAnimationFrame(() => {
      if (overlayHasFocus()) return;
      const button = tabList.current?.querySelector<HTMLButtonElement>(
        '[role="tab"][aria-selected="true"]',
      );
      button?.focus({ preventScroll: true });
      revealTab(button);
    });
  }

  function focusTab(path: string) {
    window.requestAnimationFrame(() => {
      if (overlayHasFocus()) return;
      for (const tabButton of tabList.current?.querySelectorAll<HTMLButtonElement>(
        '[role="tab"]',
      ) ?? []) {
        if (tabIdentity(tabButton.dataset.tabPath ?? "") === tabIdentity(path)) {
          tabButton.focus({ preventScroll: true });
          revealTab(tabButton);
          return;
        }
      }
      focusCurrentTab();
    });
  }

  function openTabMenu(tab: AppTab, x: number, y: number) {
    setTabMenu({ tab, x, y });
  }

  function dismissTabMenu(restoreFocus = false) {
    const path = tabMenu?.tab.path;
    setTabMenu(null);
    if (restoreFocus && path !== undefined) {
      focusTab(path);
    }
  }

  function confirmTabClose(paths: string[], action: () => void) {
    const state = useLayoutStore.getState();
    const changes = paths.flatMap((path) => {
      const id = tabIdentity(path);
      return pendingDrafts(state.viewStates[id]).map((key) => ({ id, key }));
    });
    if (!changes.length) {
      action();
      return;
    }
    if (savingPrompt || savingDraft) return;
    setPromptOnly(changes.every((change) => change.key === "prompt-editor"));
    setTabMenu(null);
    setPendingTabClose(() => () => {
      for (const { id, key } of changes) state.setTabValue(id, key, "null");
      action();
    });
  }

  function closeSingleTab(index: number) {
    const tab = tabs[index];
    if (!tab || tab.path === "/") return;
    confirmTabClose([tab.path], () => closeSingleTabConfirmed(index));
  }

  function closeSingleTabConfirmed(index: number) {
    const tab = tabs[index];
    if (!tab || tab.path === "/") return;
    // 切换后立即关闭时，BrowserRouter 已更新网址，标签高亮可能还没更新。
    const activePath = window.location.pathname;
    closeTab(tab.path);
    setTabMenu(null);
    if (tabIdentity(activePath) !== tabIdentity(tab.path)) {
      focusTab(activePath);
      return;
    }
    // 最近访问历史与标签栏顺序独立；历史中的标签都已关闭时才取最右侧普通标签。
    const path = tabPathAfterClosingActive();
    void navigate(path);
    focusTab(path);
  }

  function closeFromMenu(scope: "others" | "right" | "all") {
    if (!tabMenu) return;
    const targetPath = tabMenu.tab.path;
    const closing = tabsToClose(tabs, scope, targetPath);
    if (!closing.length) return;
    confirmTabClose(
      closing.map((tab) => tab.path),
      () => {
        if (scope === "right") closeRightTabs(targetPath);
        else if (scope === "all") closeAllTabs();
        else closeOtherTabs(targetPath);
        setTabMenu(null);
        if (closing.some((tab) => tabIdentity(tab.path) === currentIdentity)) {
          void navigate(scope === "all" ? tabPathAfterClosingActive() : targetPath);
        }
        focusCurrentTab();
      },
    );
  }

  function reopenTab() {
    setTabMenu(null);
    if (!recentlyClosed) return;
    // 仍由正常路由打开，成功进入后才从关闭记录中移除。
    void navigate(recentlyClosed);
    focusTab(recentlyClosed);
  }

  function resetTabDrag() {
    setDraggedTab(null);
    setDropTarget(null);
  }

  function targetForDrop(event: ReactDragEvent<HTMLDivElement>) {
    const element =
      event.target instanceof Element ? event.target.closest<HTMLElement>("[data-sort-tab]") : null;
    const target =
      element ??
      (event.target === event.currentTarget
        ? event.currentTarget.querySelector<HTMLElement>("[data-sort-tab]:last-child")
        : null);
    const path = target?.dataset.sortTab;
    if (!target || !path || path === "/" || path === draggedTab) return null;
    const source = tabs.find((tab) => tab.path === draggedTab);
    const destination = tabs.find((tab) => tab.path === path);
    if (!source || !destination || isPinnedTab(source) !== isPinnedTab(destination)) return null;
    const rect = target.getBoundingClientRect();
    const side = event.clientX < rect.left + rect.width / 2 ? "before" : "after";
    return { path, side } as const;
  }

  function handleTabDragOver(event: ReactDragEvent<HTMLDivElement>) {
    if (draggedTab === null) return;
    const list = event.currentTarget;
    const bounds = list.getBoundingClientRect();
    const homeRight = list.firstElementChild?.getBoundingClientRect().right ?? bounds.left;
    if (event.clientX > bounds.right - 32) list.scrollLeft += 32;
    else if (event.clientX < homeRight + 24 && list.scrollLeft > 0) list.scrollLeft -= 32;
    const target = targetForDrop(event);
    setDropTarget(target);
    if (target !== null) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
    }
  }

  function moveToTab(event: ReactKeyboardEvent<HTMLButtonElement>, index: number) {
    const key = event.key;
    if (key === "ContextMenu" || (event.shiftKey && key === "F10")) {
      const tab = tabs[index];
      if (tab === undefined) {
        return;
      }
      event.preventDefault();
      const rect = event.currentTarget.getBoundingClientRect();
      openTabMenu(tab, rect.left, rect.bottom + 4);
      return;
    }
    if (event.shiftKey && (key === "ArrowLeft" || key === "ArrowRight")) {
      event.preventDefault();
      const current = tabs[index];
      const next = tabs[index + (key === "ArrowLeft" ? -1 : 1)];
      if (current && next && current.path !== "/" && next.path !== "/") {
        moveTab(current.path, next.path, key === "ArrowLeft" ? "before" : "after");
        focusTab(current.path);
      }
      return;
    }
    if (!["ArrowLeft", "ArrowRight", "Home", "End", "Delete"].includes(key)) {
      return;
    }
    event.preventDefault();
    if (key === "Delete") {
      closeSingleTab(index);
      return;
    }
    const nextIndex =
      key === "Home"
        ? 0
        : key === "End"
          ? tabs.length - 1
          : key === "ArrowRight"
            ? (index + 1) % tabs.length
            : (index - 1 + tabs.length) % tabs.length;
    const next = tabs[nextIndex];
    if (next === undefined) {
      return;
    }
    void navigate(next.path);
    focusTab(next.path);
  }

  const compareMenu = tabMenu && compare && comparisonLabel(tabMenu.tab.path, currentIdentity);
  const labeledTabs = tabs.map((tab) => {
    const active = currentIdentity === tabIdentity(tab.path);
    const pinned = isPinnedTab(tab);
    // 恢复旧标签时以服务端会话及当前路由确定标题。
    const live = liveByPath.get(tab.path);
    const liveTitle = live ? liveTabTitle(live) : undefined;
    const creator = creatorByPath.get(tab.path);
    const creatorText = creator && `博主详情 · ${creator.name}`;
    const creatorTitle = creator && `${creatorText} · #${creator.id.slice(0, 8)}`;
    const task = taskByPath.get(tab.path);
    const taskText = task && `任务详情 · ${taskTitle(task.kind, task.stage)}`;
    const taskLabel = task && `${taskText} · #${task.id.slice(0, 8)}`;
    const glossaryOwner = glossaryByPath.get(tab.path);
    const glossaryText =
      glossaryOwner && `${navigationLabelForPath("/glossary")} · ${glossaryOwner.name}`;
    const title =
      liveTitle?.label ??
      creatorTitle ??
      taskLabel ??
      glossaryText ??
      navigationLabelForPath(tabIdentity(tab.path));
    const tabText = liveTitle?.text ?? creatorText ?? taskText ?? glossaryText ?? title;

    return {
      tab,
      path: tab.path,
      active,
      pinned,
      title,
      tabText,
      wide: Boolean(live || task),
      dirty: pendingDrafts(viewStates[tabIdentity(tab.path)]).length > 0,
    };
  });

  return (
    <>
      <div className="flex h-11 md:h-9 pointer-coarse:h-11 shrink-0 items-stretch border-b border-border bg-sidebar">
        <div
          ref={tabList}
          role="tablist"
          aria-label="应用标签页"
          className="relative flex min-w-0 flex-1 items-stretch overflow-x-auto overflow-y-hidden overscroll-x-contain md:border-r md:border-border [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
          onDragOver={handleTabDragOver}
          onDragLeave={(event) => {
            if (!(
              event.relatedTarget instanceof Node &&
              event.currentTarget.contains(event.relatedTarget)
            )) {
              setDropTarget(null);
            }
          }}
          onDrop={(event) => {
            if (draggedTab === null) return;
            event.preventDefault();
            const target = targetForDrop(event);
            if (target) moveTab(draggedTab, target.path, target.side);
            resetTabDrag();
          }}
        >
          {labeledTabs.map(({ tab, active, pinned, title, tabText, wide, dirty }, index) => {
            const home = tab.path === "/";
            const Icon = navigationItemForPath(tabIdentity(tab.path)).icon;
            return (
              <div
                key={tabIdentity(tab.path)}
                role="presentation"
                data-sort-tab={tab.path}
                className={cn(
                  "group relative flex shrink-0 items-center gap-1 pr-2 pl-4 text-xs transition-colors",
                  home
                    ? "sticky left-0 z-10 w-20 justify-center bg-sidebar px-3"
                    : wide && active
                      ? "md:w-(--detail-width)"
                      : "md:w-(--tab-width)",
                  active
                    ? "max-md:min-w-0 max-md:flex-1 bg-canvas font-medium text-accent md:shadow-[inset_0_-2px_currentColor]"
                    : "text-secondary hover:bg-surface-muted max-md:hidden",
                  draggedTab === tab.path && "opacity-50",
                  dropTarget?.path === tab.path &&
                    dropTarget.side === "before" &&
                    "before:pointer-events-none before:absolute before:inset-y-0 before:left-0 before:z-10 before:w-0.5 before:bg-accent before:content-['']",
                  dropTarget?.path === tab.path &&
                    dropTarget.side === "after" &&
                    "after:pointer-events-none after:absolute after:inset-y-0 after:right-0 after:z-10 after:w-0.5 after:bg-accent after:content-['']",
                )}
                onContextMenu={(event) => {
                  event.preventDefault();
                  openTabMenu(tab, event.clientX, event.clientY);
                }}
              >
                <button
                  type="button"
                  role="tab"
                  aria-label={title}
                  aria-description={
                    [pinned && "已固定", dirty && "未保存修改"].filter(Boolean).join("，") ||
                    undefined
                  }
                  id={`app-tab-${index}`}
                  data-tab-path={tab.path}
                  data-pinned={pinned ? "true" : undefined}
                  aria-controls="app-workspace"
                  aria-selected={active}
                  aria-haspopup="menu"
                  aria-keyshortcuts={home ? undefined : "Shift+ArrowLeft Shift+ArrowRight"}
                  tabIndex={active ? 0 : -1}
                  draggable={!home}
                  className={cn(
                    "flex min-w-0 flex-1 items-center gap-2 truncate text-left",
                    home && "justify-center",
                    (pinned || dirty) && "gap-1.5",
                    !home && "cursor-grab select-none active:cursor-grabbing",
                  )}
                  onDragStart={(event) => {
                    if (home) return;
                    event.dataTransfer.effectAllowed = "move";
                    event.dataTransfer.setData("application/x-finintel-tab", tab.path);
                    setTabMenu(null);
                    setDraggedTab(tab.path);
                    setDropTarget(null);
                  }}
                  onDragEnd={resetTabDrag}
                  onClick={() => {
                    void navigate(tab.path);
                  }}
                  onKeyDown={(event) => moveToTab(event, index)}
                  title={
                    pinned
                      ? `${title}（固定标签，右键查看更多操作）`
                      : `${title}（拖动排序，右键查看更多操作）`
                  }
                >
                  <Icon
                    aria-hidden
                    className={cn("size-3.5 shrink-0", active ? "text-accent" : "text-muted")}
                  />
                  {pinned && !home && <Pin aria-hidden className="size-3 shrink-0 text-accent" />}
                  <span className="truncate">{tabText}</span>
                  {dirty && (
                    <span
                      className="size-1.5 shrink-0 rounded-full bg-warning"
                      aria-hidden
                      title="未保存修改"
                    />
                  )}
                </button>
                {tab.path !== "/" ? (
                  <button
                    type="button"
                    aria-label={`关闭 ${title}`}
                    tabIndex={-1}
                    className={cn(
                      "grid size-5 shrink-0 place-items-center rounded text-muted transition-opacity hover:bg-border hover:text-ink max-md:hidden",
                      !active &&
                        "pointer-fine:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100",
                    )}
                    onClick={() => closeSingleTab(index)}
                  >
                    <X aria-hidden="true" className="size-3.5" />
                  </button>
                ) : null}
                {!active && index < tabs.length - 1 && (
                  <span aria-hidden className="absolute right-0 h-4 w-px bg-border" />
                )}
              </div>
            );
          })}
        </div>
        {recentlyClosed && (
          <Button
            type="button"
            variant="ghost"
            size="iconCompact"
            aria-label="重新打开关闭的标签"
            title={`重新打开 ${navigationLabelForPath(tabIdentity(recentlyClosed))}`}
            className="self-center max-md:size-11 pointer-coarse:size-11"
            onClick={reopenTab}
          >
            <Undo2 aria-hidden="true" />
          </Button>
        )}
        <Button
          type="button"
          variant="ghost"
          size="iconCompact"
          aria-label="新建搜索标签"
          title="打开全局搜索"
          className="mx-1 self-center max-md:hidden pointer-coarse:size-11"
          onClick={onSearch}
        >
          <Plus aria-hidden="true" />
        </Button>
        <span aria-hidden className="hidden h-4 w-px shrink-0 self-center bg-border md:block" />
        <TabSwitcher
          tabList={tabList}
          items={labeledTabs}
          compare={compare}
          onClose={(path) => closeSingleTab(tabs.findIndex((tab) => tab.path === path))}
          onTogglePin={toggleTabPin}
        />
      </div>

      <Dialog
        open={pendingTabClose !== null}
        onOpenChange={(open) => {
          if (!open) {
            setPendingTabClose(null);
            focusCurrentTab();
          }
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={TriangleAlert}>
              {promptOnly ? "关闭包含未保存提示词的标签？" : "关闭包含未保存修改的标签？"}
            </DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              取消关闭可继续编辑。放弃并关闭将清除所选标签中尚未保存的修改。
            </DialogDescription>
          </DialogBody>
          <DialogFooter>
            <Button
              onClick={() => {
                setPendingTabClose(null);
                focusCurrentTab();
              }}
            >
              取消关闭
            </Button>
            <Button
              variant="danger"
              onClick={() => {
                pendingTabClose?.();
                setPendingTabClose(null);
              }}
            >
              放弃并关闭
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {tabMenu !== null ? (
        <TabContextMenu
          key={`${tabMenu.tab.path}-${tabMenu.x}-${tabMenu.y}`}
          tab={tabMenu.tab}
          comparison={
            compareMenu
              ? {
                  label: compareMenu,
                  onSelect: () => {
                    dismissTabMenu(false);
                    compare(tabMenu.tab.path);
                  },
                }
              : undefined
          }
          tabs={tabs}
          x={tabMenu.x}
          y={tabMenu.y}
          onCloseCurrent={() =>
            closeSingleTab(tabs.findIndex((tab) => tab.path === tabMenu.tab.path))
          }
          onCloseOthers={() => closeFromMenu("others")}
          onCloseRight={() => closeFromMenu("right")}
          onReopen={recentlyClosed ? reopenTab : undefined}
          onCloseAll={() => closeFromMenu("all")}
          onTogglePin={() => {
            toggleTabPin(tabMenu.tab.path);
            dismissTabMenu(true);
          }}
          onDismiss={dismissTabMenu}
        />
      ) : null}
    </>
  );
}

function StatusBar({
  healthState,
  fakeMode,
  health,
}: {
  healthState: ServiceState;
  fakeMode: boolean;
  health: Health | undefined;
}) {
  const { session } = useSession();
  const sse = useSseCoordinator();
  const snapshotQuery = useQuery<Snapshot>({
    queryKey: queryKeys.snapshot,
    queryFn: ({ signal }) => getSnapshot(signal),
    refetchInterval: 10_000,
  });
  const denied =
    isProblemError(snapshotQuery.error) &&
    (snapshotQuery.error.forbidden || snapshotQuery.error.unauthenticated);
  const snapshot = denied ? undefined : snapshotQuery.data;
  const stale = !!snapshot && (snapshotQuery.isError || snapshotQuery.isPaused);
  // 短时刷新失败仍保留已打开的身份交接，不能由状态栏替用户中止验证。
  const serviceReady = health?.status === "ok";

  return (
    <footer
      aria-label="全局状态栏"
      className="flex h-10 min-w-0 items-center gap-2 overflow-x-auto whitespace-nowrap border-t border-border bg-surface px-2 text-xs text-secondary lg:gap-4 lg:px-4"
    >
      <ServiceDetails service={healthState} health={healthState === "error" ? undefined : health} />
      <RealtimeStatus status={sse.status} lastEventAt={sse.lastEventAt} />
      {(stale || snapshotQuery.isError || snapshotQuery.isPaused) && (
        <div role="status" className="inline-flex shrink-0 items-center gap-1 text-xs text-warning">
          <Link to="/tasks" className="underline">
            任务
          </Link>
          与
          <Link to="/settings/billing" className="underline">
            费用
          </Link>
          <span>{stale ? "刷新异常 · 上次结果" : "暂时无法读取"}</span>
          {!denied && (
            <button
              type="button"
              className="min-h-8 px-1 text-accent"
              disabled={snapshotQuery.isFetching}
              onClick={() => void snapshotQuery.refetch()}
            >
              重试
            </button>
          )}
        </div>
      )}
      <div className="@container hidden min-w-0 flex-1 items-center gap-4 sm:flex">
        <Link
          to="/tasks"
          title="打开任务中心"
          className="hidden shrink-0 items-center gap-1.5 rounded border-l border-border pl-4 hover:text-accent focus-visible:outline-accent @min-[7rem]:inline-flex"
        >
          <ListChecks aria-hidden className="size-4 text-muted" />
          任务{" "}
          <span className="font-medium tabular-nums text-ink">
            {snapshotQuery.isLoading ? (
              <Skeleton className="w-6" />
            ) : (
              (snapshot?.active_tasks.length ?? "不可用")
            )}
          </span>
        </Link>
        <Link
          to="/settings/billing"
          title={
            snapshot
              ? `今日用量 ${periodUsage(snapshot.budget, "day")} · 打开用量与费用`
              : "打开用量与费用"
          }
          className="hidden min-w-0 items-center gap-1.5 rounded hover:text-accent focus-visible:outline-accent @min-[19rem]:inline-flex"
        >
          <WalletCards aria-hidden className="size-4 text-muted" />
          今日费用{" "}
          <span className="min-w-0 truncate font-medium text-ink">
            {snapshotQuery.isLoading ? (
              <Skeleton className="w-10" />
            ) : snapshot ? (
              formatMoney(snapshot.budget.day_spent, snapshot.budget.currency)
            ) : (
              "不可用"
            )}
          </span>
          {snapshot && (
            <span className="hidden truncate tabular-nums @min-[38rem]:inline">
              · 用量 {periodUsage(snapshot.budget, "day")}
            </span>
          )}
        </Link>
      </div>
      <div className="ml-auto flex shrink-0 items-center">
        {serviceReady && !fakeMode && session?.authenticated && <DouyinVerification />}
        <ConfigReadinessStatus serviceReady={healthState === "ok"} />
        <PlatformAuthStatus serviceReady={serviceReady} fakeMode={fakeMode} />
      </div>
    </footer>
  );
}

export function AppShell() {
  const [panel, setPanel] = useState<AuthPanel>(null);
  return (
    <PlatformAuthContext value={{ panel, setPanel }}>
      <NotificationHealthProvider>
        <ShellContent />
      </NotificationHealthProvider>
    </PlatformAuthContext>
  );
}

function ShellContent() {
  const showPlanned = useLayoutStore((state) => state.showPlanned);
  const location = useLocation();
  const navigate = useNavigate();
  const { session, logout, logoutPending, errorMessage } = useSession();
  const [commandOpen, setCommandOpen] = useState(false);
  const mobileNavigationButtonRef = useRef<HTMLButtonElement>(null);
  const tabs = useLayoutStore((state) => state.tabs);
  const sidebarCollapsed = useLayoutStore((state) => state.sidebarCollapsed);
  const toggleSidebar = useLayoutStore((state) => state.toggleSidebar);
  const mobileNavigationOpen = useLayoutStore((state) => state.mobileNavigationOpen);
  const setMobileNavigationOpen = useLayoutStore((state) => state.setMobileNavigationOpen);
  const openTab = useLayoutStore((state) => state.openTab);
  const setTabScroll = useLayoutStore((state) => state.setTabScroll);
  const currentPath = `${location.pathname}${location.search}`;
  const currentIdentity = tabIdentity(currentPath);
  const workspace = useRef<HTMLDivElement>(null);
  const currentOutlet = useOutlet();
  const { pinned, controls, bar } = useWorkspacePlayback({
    workspace,
    currentIdentity,
    currentPath,
    currentOutlet,
    tabs,
  });
  const frame = useRef<HTMLDivElement>(null);
  const { pair, open: compare, width, copies, exit } = useComparison(currentIdentity, tabs, frame);
  const currentTabIndex = Math.max(
    0,
    tabs.findIndex((tab) => tabIdentity(tab.path) === tabIdentity(currentPath)),
  );
  const healthQuery = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
    refetchInterval: 30_000,
  });

  useEffect(() => {
    const label = navigationLabelForPath(tabIdentity(location.pathname));
    openTab({ path: currentPath, title: label });
    document.title = `${label} · FinIntel`;
  }, [currentPath, location.pathname, openTab]);

  useLayoutEffect(() => {
    const node = workspace.current;
    if (!node) return;
    const saved = useLayoutStore.getState().viewStates[currentIdentity]?.scrollTop ?? 0;
    let pending: number | undefined;
    let timer: number | undefined;
    function flush() {
      if (pending !== undefined) setTabScroll(currentIdentity, pending);
      window.clearTimeout(timer);
      pending = undefined;
      timer = undefined;
    }
    function remember() {
      pending = restoration.position();
      timer ??= window.setTimeout(flush, 120);
    }
    const restoration = restoreWorkspaceScroll(node, saved, remember);
    node.addEventListener("scroll", remember);
    window.addEventListener("pagehide", flush);
    return () => {
      node.removeEventListener("scroll", remember);
      window.removeEventListener("pagehide", flush);
      restoration.stop();
      // 标签复用同一 DOM。换页前写回原标签，避免新标签的滚动覆盖它。
      flush();
    };
  }, [currentIdentity, setTabScroll]);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.repeat || isComposingKey(event)) return;
      if ((event.metaKey || event.ctrlKey) && event.key.toLocaleLowerCase() === "k") {
        event.preventDefault();
        setCommandOpen((value) => !value);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);

  const healthState: ServiceState =
    healthQuery.isError || healthQuery.fetchStatus === "paused"
      ? "error"
      : healthQuery.data === undefined
        ? "pending"
        : healthQuery.data.status === "ok"
          ? "ok"
          : "degraded";
  const fakeMode =
    healthQuery.data !== undefined &&
    healthQuery.data.status === "ok" &&
    runtimeMode(healthQuery.data) === "fake";
  const liveDetail = /^\/live\/[^/]+$/.test(currentIdentity);
  const outletEntries: { identity: string; node: ReactNode; active: boolean }[] = [];
  if (
    pinned !== null &&
    pinned.identity !== currentIdentity &&
    pinned.node !== null &&
    pinned.node !== undefined
  ) {
    outletEntries.push({ identity: pinned.identity, node: pinned.node, active: false });
  }
  outletEntries.push({ identity: currentIdentity, node: currentOutlet, active: true });

  return (
    <div className="grid h-screen grid-rows-[56px_minmax(0,1fr)_40px] pb-[env(safe-area-inset-bottom)] supports-[height:100dvh]:h-dvh bg-canvas text-ink">
      <header
        aria-label="全局工具栏"
        className="flex min-w-0 items-stretch border-b border-border bg-surface"
      >
        <div
          className={cn(
            "flex shrink-0 items-center gap-1 bg-surface px-1 min-[420px]:gap-2 min-[420px]:px-2 sm:px-3 md:border-r md:border-border md:bg-sidebar",
            sidebarCollapsed ? "md:w-14 md:justify-center md:px-0" : "md:w-[220px]",
          )}
        >
          <Button
            ref={mobileNavigationButtonRef}
            type="button"
            variant="ghost"
            size="iconCompact"
            className="fi-navigation-trigger md:hidden"
            aria-label="打开导航"
            onClick={() => setMobileNavigationOpen(true)}
          >
            <Menu aria-hidden="true" />
          </Button>
          <button
            type="button"
            className="hidden min-w-0 shrink-0 items-center gap-2.5 min-[360px]:flex"
            onClick={() => {
              void navigate("/");
            }}
          >
            <span className="grid size-8 shrink-0 place-items-center rounded-[7px] bg-accent text-xs font-semibold text-accent-foreground">
              FI
            </span>
            <span
              className={cn(
                "hidden text-base font-semibold tracking-tight text-ink sm:inline",
                sidebarCollapsed && "md:hidden",
              )}
            >
              FinIntel
            </span>
          </button>
        </div>

        <div className="flex min-w-0 flex-1 items-center gap-1 pr-1 min-[420px]:gap-2 min-[420px]:px-3 xl:gap-2.5 xl:px-4">
          <button
            type="button"
            data-testid="global-search-trigger"
            aria-label="搜索或跳转"
            onClick={() => setCommandOpen(true)}
            className="flex h-9 min-w-8 flex-1 items-center justify-center gap-2 rounded-[6px] border border-transparent bg-surface-muted px-1 text-left text-xs text-muted transition-colors hover:border-border hover:bg-surface min-[420px]:justify-start min-[420px]:px-3 sm:max-w-[280px] xl:max-w-[360px]"
          >
            <Search aria-hidden="true" className="size-3.5 shrink-0" />
            <span className="hidden truncate min-[420px]:inline">搜索或跳转</span>
            <kbd className="ml-auto hidden h-5 items-center gap-0.5 rounded-[4px] border border-border bg-surface px-1.5 font-sans text-[10px] leading-none text-muted sm:inline-flex">
              <Command aria-hidden="true" className="size-3" />K
            </kbd>
          </button>

          {showPlanned && (
            <button
              type="button"
              className="hidden h-9 shrink-0 cursor-not-allowed items-center gap-1.5 rounded-[6px] px-2.5 text-xs text-muted transition-colors duration-150 hover:bg-surface-muted lg:inline-flex"
              title="链接导入尚未接入"
              disabled
            >
              <Plus aria-hidden="true" className="size-3.5" />
              <span>导入链接</span>
              <span className="rounded-[4px] bg-surface-muted px-1.5 py-0.5 text-[10px] leading-none">
                未接入
              </span>
            </button>
          )}

          <div className="ml-auto flex shrink-0 items-center gap-0.5 min-[420px]:gap-1 sm:gap-1.5">
            {session?.authenticated && <NotificationBell />}
            <ThemeControls />
            <span aria-hidden="true" className="mx-0.5 hidden h-5 w-px bg-border sm:block" />
            <Button
              type="button"
              variant="ghost"
              size="iconCompact"
              aria-label={logoutPending ? "正在注销" : "注销"}
              loading={logoutPending}
              title={`注销 ${session?.authenticated ? "当前会话" : ""}`}
              onClick={() => void logout().catch(() => undefined)}
            >
              <LogOut aria-hidden="true" />
            </Button>
          </div>
        </div>
      </header>

      <div
        className={cn(
          "grid min-h-0 grid-cols-1",
          sidebarCollapsed
            ? "md:grid-cols-[56px_minmax(0,1fr)]"
            : "md:grid-cols-[220px_minmax(0,1fr)]",
        )}
      >
        <aside className="hidden min-h-0 border-r border-border bg-sidebar md:flex md:flex-col">
          <div className="min-h-0 flex-1">
            <SidebarNavigation />
          </div>
          <Button
            type="button"
            variant="ghost"
            className="m-2 justify-start text-xs"
            aria-label={sidebarCollapsed ? "展开侧栏" : "折叠侧栏"}
            onClick={toggleSidebar}
          >
            {sidebarCollapsed ? (
              <ChevronRight aria-hidden="true" />
            ) : (
              <>
                <ChevronLeft aria-hidden="true" />
                折叠导航
              </>
            )}
          </Button>
        </aside>
        <main className="flex min-h-0 min-w-0 flex-col">
          <WorkspacePlaybackContext value={controls}>
            <AppTabs onSearch={() => setCommandOpen(true)} compare={compare} />
            {bar}
            <div className="flex min-h-0 min-w-0 flex-1" ref={frame}>
              <div className="flex flex-col min-w-0 min-h-0 flex-1">
                {pair && (
                  <div className="flex h-[41px] shrink-0 items-center border-b border-border bg-surface px-4 text-xs text-secondary">
                    当前页 · {navigationLabelForPath(currentIdentity)}
                  </div>
                )}
                <div
                  ref={workspace}
                  id="app-workspace"
                  data-workspace-scroll=""
                  role="tabpanel"
                  aria-labelledby={`app-tab-${currentTabIndex}`}
                  tabIndex={0}
                  className="@container/workspace app-scrollbar min-h-0 min-w-0 flex-1 overflow-x-hidden overflow-y-auto bg-canvas"
                >
                  <div
                    className={cn(
                      "mx-auto min-h-full w-full max-w-[1600px] p-4 @[51rem]/workspace:has-[>[data-live-detail]]:h-full",
                      !pair && "sm:p-6",
                    )}
                  >
                    {outletEntries.map((entry) => {
                      const background = !entry.active;
                      return (
                        <div
                          key={entry.identity}
                          data-pip-outlet={background ? "background" : "active"}
                          data-live-detail={entry.active && liveDetail ? "" : undefined}
                          aria-hidden={background || undefined}
                          inert={background || undefined}
                          className={cn(
                            background
                              ? "pointer-events-none fixed top-0 left-[-200vw] select-none"
                              : liveDetail && "@[51rem]/workspace:h-full",
                          )}
                          style={background ? { width: pinned?.width ?? "100vw" } : undefined}
                        >
                          <TabIdentityContext value={entry.identity}>
                            <Suspense fallback={<PageLoading />}>{entry.node}</Suspense>
                          </TabIdentityContext>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
              {pair && (
                <WorkspaceComparison
                  key={pair.path}
                  pair={pair}
                  width={width}
                  copies={copies}
                  onExit={exit}
                />
              )}
            </div>
          </WorkspacePlaybackContext>
        </main>
      </div>
      <StatusBar health={healthQuery.data} healthState={healthState} fakeMode={fakeMode} />

      <Dialog open={mobileNavigationOpen} onOpenChange={setMobileNavigationOpen}>
        <DialogSheetContent
          className="fi-navigation md:hidden"
          closeLabel="关闭导航"
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            mobileNavigationButtonRef.current?.focus();
          }}
        >
          <DialogHeader className="flex h-14 items-center px-4 pr-12 py-0">
            <DialogTitle icon={Menu}>FinIntel 导航</DialogTitle>
          </DialogHeader>
          <DialogDescription className="sr-only">
            选择页面。可在导航底部切换是否显示规划中页面。
          </DialogDescription>
          <DialogBody className="p-0">
            <SidebarNavigation mobile />
          </DialogBody>
        </DialogSheetContent>
      </Dialog>

      {commandOpen && <CommandPalette open onOpenChange={setCommandOpen} />}

      {errorMessage !== null ? (
        <div
          role="alert"
          className="fi-rise-in fixed top-16 right-3 z-30 max-w-sm rounded-[6px] border border-danger/30 bg-surface px-3 py-2 text-sm text-danger shadow-[var(--fi-shadow)] sm:right-4"
        >
          {errorMessage}
        </div>
      ) : null}
    </div>
  );
}
