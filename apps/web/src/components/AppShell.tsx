import { Spinner, Skeleton } from "./ui/skeleton";
import { ServiceDetails } from "./ServiceDetails";
import { sseLabels } from "../sse/labels";
import { useQuery } from "@tanstack/react-query";
import {
  Bell,
  ListChecks,
  WalletCards,
  ShieldCheck,
  ShieldAlert,
  Wifi,
  WifiOff,
  ChevronLeft,
  ChevronRight,
  Command,
  LogOut,
  Menu,
  Monitor,
  Moon,
  Pin,
  Plus,
  Search,
  Sun,
  X,
} from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";

import { queryKeys } from "../api/queryKeys";
import { getHealth, getSnapshot, runtimeMode, type Health, type Snapshot } from "../api/session";
import { useSession } from "../session/SessionProvider";
import { useSseCoordinator } from "../sse/SseCoordinator";
import { useLayoutStore, type AppTab, type ThemePreference } from "../stores/layoutStore";
import { cn } from "../lib/utils";
import { DouyinVerification } from "./DouyinVerification";
import { CommandPalette } from "./CommandPalette";
import { navigationGroups, navigationItems, navigationLabelForPath } from "./navigation";
import { PlatformAuthContext, type AuthPanel } from "./platformAuthContext";
import { PlatformAuthStatus } from "./PlatformAuthStatus";
import { TabContextMenu } from "./TabContextMenu";
import { Button } from "./ui/button";
import { Dialog, DialogDescription, DialogSheetContent, DialogTitle } from "./ui/dialog";

type HealthState = "ok" | "degraded" | "pending" | "error";

function ThemeButton({
  preference,
  value,
  label,
  icon: Icon,
  showLabel = false,
}: {
  preference: ThemePreference;
  value: ThemePreference;
  label: string;
  icon: typeof Sun;
  showLabel?: boolean;
}) {
  const setTheme = useLayoutStore((state) => state.setTheme);
  return (
    <Button
      type="button"
      variant={showLabel && preference === value ? "secondary" : "ghost"}
      size={showLabel ? "compact" : "iconCompact"}
      aria-label={label}
      title={label}
      aria-pressed={preference === value}
      className={cn(
        "min-w-0",
        showLabel
          ? preference === value && "border-accent/35 bg-accent-soft text-accent"
          : preference === value
            ? "size-7 border-border bg-surface text-accent shadow-sm"
            : "size-7 border-transparent text-muted hover:bg-surface/70 hover:text-ink",
      )}
      onClick={() => setTheme(value)}
    >
      <Icon aria-hidden="true" />
      {showLabel ? <span className="truncate">{label}</span> : null}
    </Button>
  );
}

function ThemeControls({ showLabels = false }: { showLabels?: boolean }) {
  const preference = useLayoutStore((state) => state.theme);
  return (
    <div
      role="group"
      aria-label="界面主题"
      className={cn(
        showLabels
          ? "grid grid-cols-1 gap-1"
          : "flex items-center rounded-[8px] bg-surface-muted p-0.5",
      )}
    >
      <ThemeButton
        preference={preference}
        value="light"
        label="浅色主题"
        icon={Sun}
        showLabel={showLabels}
      />
      <ThemeButton
        preference={preference}
        value="dark"
        label="深色主题"
        icon={Moon}
        showLabel={showLabels}
      />
      <ThemeButton
        preference={preference}
        value="system"
        label="跟随系统主题"
        icon={Monitor}
        showLabel={showLabels}
      />
    </div>
  );
}

function SidebarNavigation({ mobile = false }: { mobile?: boolean }) {
  const location = useLocation();
  const navigate = useNavigate();
  const collapsed = useLayoutStore((state) => state.sidebarCollapsed);
  const setMobileNavigationOpen = useLayoutStore((state) => state.setMobileNavigationOpen);
  const isCollapsed = mobile ? false : collapsed;

  return (
    <nav aria-label="主导航" className="app-scrollbar h-full overflow-y-auto px-2 py-3">
      {navigationGroups.map((group) => (
        <div key={group} className="mb-3">
          {!isCollapsed ? (
            <div className="px-2 pb-1 text-[11px] font-medium tracking-[0.08em] text-muted">
              {group}
            </div>
          ) : null}
          <ul className="space-y-0.5">
            {navigationItems
              .filter((item) => item.group === group)
              .map((item) => {
                const Icon = item.icon;
                const active =
                  item.path === "/"
                    ? location.pathname === "/"
                    : location.pathname === item.path ||
                      location.pathname.startsWith(`${item.path}/`);
                return (
                  <li key={item.path}>
                    <button
                      type="button"
                      title={isCollapsed ? item.title : undefined}
                      aria-current={active ? "page" : undefined}
                      onClick={() => {
                        void navigate(item.path);
                        setMobileNavigationOpen(false);
                      }}
                      className={cn(
                        "flex h-9 w-full items-center gap-2.5 rounded-[6px] px-2 text-left text-sm transition-colors duration-150 ease-out",
                        active
                          ? "bg-accent-soft font-medium text-accent"
                          : "text-secondary hover:bg-surface-muted hover:text-ink",
                        isCollapsed && "justify-center px-0",
                      )}
                    >
                      <Icon aria-hidden="true" className="size-4 shrink-0" />
                      {!isCollapsed ? <span className="truncate">{item.title}</span> : null}
                    </button>
                  </li>
                );
              })}
          </ul>
        </div>
      ))}
    </nav>
  );
}

function AppTabs() {
  const location = useLocation();
  const navigate = useNavigate();
  const tabs = useLayoutStore((state) => state.tabs);
  const closeTab = useLayoutStore((state) => state.closeTab);
  const closeOtherTabs = useLayoutStore((state) => state.closeOtherTabs);
  const closeAllTabs = useLayoutStore((state) => state.closeAllTabs);
  const [tabMenu, setTabMenu] = useState<{
    tab: AppTab;
    x: number;
    y: number;
  } | null>(null);
  const currentPath = `${location.pathname}${location.search}`;

  useEffect(() => {
    setTabMenu(null);
  }, [currentPath]);

  useEffect(() => {
    const frame = window.requestAnimationFrame(() => {
      document
        .querySelector<HTMLButtonElement>('[role="tab"][aria-selected="true"]')
        ?.scrollIntoView({ block: "nearest", inline: "nearest" });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [currentPath, tabs.length]);

  function focusCurrentTab() {
    window.requestAnimationFrame(() => {
      document.querySelector<HTMLButtonElement>('[role="tab"][aria-selected="true"]')?.focus();
    });
  }

  function focusTab(path: string) {
    window.requestAnimationFrame(() => {
      for (const tabButton of document.querySelectorAll<HTMLButtonElement>('[role="tab"]')) {
        if (tabButton.dataset.tabPath === path) {
          tabButton.focus();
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

  function closeCurrentFromMenu() {
    if (tabMenu === null || tabMenu.tab.path === "/") {
      return;
    }
    const activeTabClosed = currentPath === tabMenu.tab.path;
    closeTab(tabMenu.tab.path);
    setTabMenu(null);
    if (activeTabClosed) {
      void navigate("/");
    }
    focusCurrentTab();
  }

  function closeOthersFromMenu() {
    if (tabMenu === null) {
      return;
    }
    const targetPath = tabMenu.tab.path;
    const currentTabClosed = currentPath !== "/" && currentPath !== targetPath;
    closeOtherTabs(targetPath);
    setTabMenu(null);
    if (currentTabClosed) {
      void navigate(targetPath);
    }
    focusCurrentTab();
  }

  function closeAllFromMenu() {
    if (tabMenu === null) {
      return;
    }
    closeAllTabs();
    setTabMenu(null);
    if (currentPath !== "/") {
      void navigate("/");
    }
    focusCurrentTab();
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
    if (!["ArrowLeft", "ArrowRight", "Home", "End", "Delete"].includes(key)) {
      return;
    }
    event.preventDefault();
    if (key === "Delete") {
      const current = tabs[index];
      if (current !== undefined && current.path !== "/") {
        closeTab(current.path);
        const fallback = tabs[Math.max(0, index - 1)] ?? tabs[0];
        if (currentPath === current.path && fallback !== undefined) {
          void navigate(fallback.path);
        }
      }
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
    window.requestAnimationFrame(() => {
      document.getElementById(`app-tab-${nextIndex}`)?.focus();
    });
  }

  return (
    <>
      <div className="flex h-9 shrink-0 items-stretch border-b border-border bg-sidebar">
        <div
          role="tablist"
          aria-label="应用标签页"
          className="app-scrollbar flex min-w-0 flex-1 items-stretch overflow-x-auto"
        >
          {tabs.map((tab, index) => {
            const active = currentPath === tab.path;
            const pinned = tab.path === "/";
            // 恢复旧标签时也使用当前路由的标题。
            const title = navigationLabelForPath(tab.path);
            return (
              <div
                key={tab.path}
                role="presentation"
                className={cn(
                  "group relative flex min-w-28 max-w-52 items-center border-r border-border px-3 text-xs transition-[background-color,color] duration-150 ease-out",
                  active ? "bg-canvas text-ink" : "text-secondary",
                  !active && "hover:bg-surface-muted",
                  pinned &&
                    "sticky left-0 z-10 shrink-0 bg-sidebar shadow-[4px_0_8px_-6px_rgba(15,23,42,0.28)]",
                  pinned && active && "bg-canvas",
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
                  id={`app-tab-${index}`}
                  data-tab-path={tab.path}
                  data-pinned={pinned ? "true" : undefined}
                  aria-controls="app-workspace"
                  aria-selected={active}
                  aria-haspopup="menu"
                  tabIndex={active ? 0 : -1}
                  className="flex min-w-0 flex-1 items-center gap-1.5 truncate text-left"
                  onClick={() => {
                    void navigate(tab.path);
                  }}
                  onKeyDown={(event) => moveToTab(event, index)}
                  title={
                    pinned
                      ? `${title}（固定标签，右键查看更多操作）`
                      : `${title}（右键查看更多操作）`
                  }
                >
                  {pinned ? (
                    <Pin aria-hidden="true" className="size-3 shrink-0 text-muted" />
                  ) : null}
                  <span className="truncate">
                    {tab.path.startsWith("/live/") ? "直播详情" : title}
                  </span>
                </button>
                {tab.path !== "/" ? (
                  <button
                    type="button"
                    aria-label={`关闭 ${title}`}
                    tabIndex={-1}
                    className="ml-2 grid size-5 place-items-center rounded-[4px] text-muted opacity-70 transition-[background-color,color,opacity,transform] duration-150 ease-out hover:bg-surface-muted hover:text-ink active:scale-90 group-hover:opacity-100"
                    onClick={() => {
                      closeTab(tab.path);
                      if (active) {
                        void navigate("/");
                      }
                    }}
                  >
                    <X aria-hidden="true" className="size-3.5" />
                  </button>
                ) : null}
              </div>
            );
          })}
        </div>
        <Button
          type="button"
          variant="ghost"
          size="iconCompact"
          aria-label="新建搜索标签"
          title="打开全局搜索"
          className="m-0.5"
          onClick={() =>
            window.dispatchEvent(new KeyboardEvent("keydown", { key: "k", metaKey: true }))
          }
        >
          <Plus aria-hidden="true" />
        </Button>
      </div>

      {tabMenu !== null ? (
        <TabContextMenu
          key={`${tabMenu.tab.path}-${tabMenu.x}-${tabMenu.y}`}
          tab={tabMenu.tab}
          tabs={tabs}
          x={tabMenu.x}
          y={tabMenu.y}
          onCloseCurrent={closeCurrentFromMenu}
          onCloseOthers={closeOthersFromMenu}
          onCloseAll={closeAllFromMenu}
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
  healthState: HealthState;
  fakeMode: boolean;
  health: Health | undefined;
}) {
  const { session } = useSession();
  const sse = useSseCoordinator();
  const snapshotQuery = useQuery<Snapshot>({
    queryKey: queryKeys.snapshot,
    queryFn: ({ signal }) => getSnapshot(signal),
    enabled: false,
  });
  const snapshot = snapshotQuery.data;
  const connecting = ["initializing", "connecting", "reconnecting", "resetting"].includes(
    sse.status,
  );
  const serviceLabel =
    healthState === "ok"
      ? "本地服务正常"
      : healthState === "error"
        ? "服务状态未知"
        : healthState === "pending"
          ? "检查服务中"
          : "服务降级";
  const realtimeLabel = sseLabels[sse.status];
  const serviceReady = healthState === "ok";
  const online = sse.status === "connected";
  const Connection = online ? Wifi : WifiOff;
  const SessionIcon = session?.authenticated ? ShieldCheck : ShieldAlert;

  return (
    <footer className="flex h-10 items-center gap-3 overflow-hidden whitespace-nowrap border-t border-border bg-surface px-3 text-xs text-secondary sm:gap-4 sm:px-4">
      <ServiceDetails
        pending={healthState === "pending"}
        label={serviceLabel}
        health={health}
        budget={snapshot?.budget}
      />
      <span className="inline-flex shrink-0 items-center gap-1.5">
        {connecting ? (
          <Spinner className="text-accent" />
        ) : (
          <Connection
            aria-hidden
            className={cn("size-4", online ? "text-success" : "text-warning")}
          />
        )}
        {realtimeLabel}
        <span id="connection-detail" />
      </span>
      <div className="hidden items-center gap-4 border-l border-border pl-4 sm:flex">
        <span className="inline-flex items-center gap-1.5">
          <ListChecks aria-hidden className="size-4 text-muted" />
          任务{" "}
          <span className="font-medium tabular-nums text-ink">
            {snapshotQuery.isLoading ? (
              <Skeleton className="w-6" />
            ) : (
              (snapshot?.active_tasks.length ?? "不可用")
            )}
          </span>
        </span>
        <span className="hidden items-center gap-1.5 md:inline-flex">
          <WalletCards aria-hidden className="size-4 text-muted" />
          预算{" "}
          <span className="font-medium text-ink">
            {snapshotQuery.isLoading ? (
              <Skeleton className="w-10" />
            ) : snapshot?.budget.revision === 0 ? (
              "未配置"
            ) : (
              (snapshot?.budget.currency ?? "不可用")
            )}
          </span>
        </span>
        <span className="hidden items-center gap-1.5 lg:inline-flex">
          <SessionIcon
            aria-hidden
            className={cn("size-4", session?.authenticated ? "text-success" : "text-warning")}
          />
          {session?.authenticated ? "会话已验证" : "会话未验证"}
        </span>
      </div>
      <div className="ml-auto flex shrink-0 items-center">
        {serviceReady && !fakeMode && session?.authenticated && <DouyinVerification />}
        <PlatformAuthStatus serviceReady={serviceReady} fakeMode={fakeMode} />
      </div>
    </footer>
  );
}

export function AppShell() {
  const [panel, setPanel] = useState<AuthPanel>(null);
  return (
    <PlatformAuthContext value={{ panel, setPanel }}>
      <ShellContent />
    </PlatformAuthContext>
  );
}

function ShellContent() {
  const location = useLocation();
  const navigate = useNavigate();
  const { session, logout, logoutPending, errorMessage } = useSession();
  const sse = useSseCoordinator();
  const [commandOpen, setCommandOpen] = useState(false);
  const mobileNavigationButtonRef = useRef<HTMLButtonElement>(null);
  const tabs = useLayoutStore((state) => state.tabs);
  const sidebarCollapsed = useLayoutStore((state) => state.sidebarCollapsed);
  const toggleSidebar = useLayoutStore((state) => state.toggleSidebar);
  const mobileNavigationOpen = useLayoutStore((state) => state.mobileNavigationOpen);
  const setMobileNavigationOpen = useLayoutStore((state) => state.setMobileNavigationOpen);
  const openTab = useLayoutStore((state) => state.openTab);
  const currentPath = `${location.pathname}${location.search}`;
  const currentTabIndex = Math.max(
    0,
    tabs.findIndex((tab) => tab.path === currentPath),
  );
  const healthQuery = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
    refetchInterval: 30_000,
  });

  useEffect(() => {
    const label = navigationLabelForPath(location.pathname);
    openTab({ path: currentPath, title: label });
    document.title = `${label} · FinIntel`;
  }, [currentPath, location.pathname, openTab]);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLocaleLowerCase() === "k") {
        event.preventDefault();
        setCommandOpen((value) => !value);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, []);

  const healthState: HealthState =
    healthQuery.data === undefined
      ? healthQuery.isError
        ? "error"
        : "pending"
      : healthQuery.data.status === "ok"
        ? "ok"
        : "degraded";
  const fakeMode =
    healthQuery.data !== undefined &&
    healthQuery.data.status === "ok" &&
    runtimeMode(healthQuery.data) === "fake";

  return (
    <div className="grid h-screen grid-rows-[56px_minmax(0,1fr)_40px] pb-[env(safe-area-inset-bottom)] supports-[height:100dvh]:h-dvh bg-canvas text-ink">
      <header className="flex min-w-0 items-stretch border-b border-border bg-surface">
        <div
          className={cn(
            "flex shrink-0 items-center gap-2 bg-surface px-2 sm:px-3 md:border-r md:border-border md:bg-sidebar",
            sidebarCollapsed ? "md:w-14 md:justify-center md:px-0" : "md:w-[220px]",
          )}
        >
          <Button
            ref={mobileNavigationButtonRef}
            type="button"
            variant="ghost"
            size="iconCompact"
            className="md:hidden"
            aria-label="打开导航"
            onClick={() => setMobileNavigationOpen(true)}
          >
            <Menu aria-hidden="true" />
          </Button>
          <button
            type="button"
            className="flex min-w-0 shrink-0 items-center gap-2.5"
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

        <div className="flex min-w-0 flex-1 items-center gap-2 px-3 xl:gap-2.5 xl:px-4">
          <button
            type="button"
            data-testid="global-search-trigger"
            onClick={() => setCommandOpen(true)}
            className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-[6px] border border-transparent bg-surface-muted px-3 text-left text-xs text-muted transition-colors hover:border-border hover:bg-surface sm:max-w-[280px] xl:max-w-[360px]"
          >
            <Search aria-hidden="true" className="size-3.5 shrink-0" />
            <span className="truncate">搜索或跳转</span>
            <kbd className="ml-auto hidden h-5 items-center gap-0.5 rounded-[4px] border border-border bg-surface px-1.5 font-sans text-[10px] leading-none text-muted sm:inline-flex">
              <Command aria-hidden="true" className="size-3" />K
            </kbd>
          </button>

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

          <div className="ml-auto flex shrink-0 items-center gap-1 sm:gap-1.5">
            <Button
              type="button"
              variant="ghost"
              size="iconCompact"
              className="hidden text-muted md:inline-flex"
              aria-label="通知，尚未接入"
              title="通知中心尚未接入"
              disabled
            >
              <Bell aria-hidden="true" />
            </Button>
            <div className="hidden sm:block">
              <ThemeControls />
            </div>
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
          <AppTabs />
          <div
            id="app-workspace"
            role="tabpanel"
            aria-labelledby={`app-tab-${currentTabIndex}`}
            tabIndex={0}
            className="app-scrollbar min-h-0 flex-1 overflow-y-auto bg-canvas"
          >
            <div className="mx-auto min-h-full w-full max-w-[1600px] p-4 sm:p-6">
              <Outlet />
            </div>
          </div>
        </main>
      </div>
      <StatusBar health={healthQuery.data} healthState={healthState} fakeMode={fakeMode} />

      <Dialog open={mobileNavigationOpen} onOpenChange={setMobileNavigationOpen}>
        <DialogSheetContent
          className="md:hidden"
          closeLabel="关闭导航"
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            mobileNavigationButtonRef.current?.focus();
          }}
        >
          <div className="flex h-14 items-center border-b border-border px-4 pr-12">
            <DialogTitle className="font-semibold">FinIntel 导航</DialogTitle>
          </div>
          <DialogDescription className="sr-only">
            选择工作台、财经研究或管理中心页面。
          </DialogDescription>
          <div className="min-h-0 flex-1">
            <SidebarNavigation mobile />
          </div>
          <div className="border-t border-border p-4">
            <div className="mb-2 text-xs font-medium text-muted">界面主题</div>
            <ThemeControls showLabels />
          </div>
        </DialogSheetContent>
      </Dialog>

      <CommandPalette open={commandOpen} onOpenChange={setCommandOpen} />

      {errorMessage !== null ? (
        <div
          role="alert"
          className="fi-rise-in fixed top-16 right-3 z-30 max-w-sm rounded-[6px] border border-danger/30 bg-surface px-3 py-2 text-sm text-danger shadow-[var(--fi-shadow)] sm:right-4"
        >
          {errorMessage}
        </div>
      ) : null}

      <div className="sr-only" aria-live="polite">
        {sse.status === "reconnecting" ? "实时连接中断，正在重连" : null}
      </div>
    </div>
  );
}
