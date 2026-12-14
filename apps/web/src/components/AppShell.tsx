import { useQuery } from "@tanstack/react-query";
import {
  Bell,
  ChevronLeft,
  ChevronRight,
  Command,
  LogOut,
  Menu,
  Monitor,
  Moon,
  Plus,
  Search,
  Sun,
  X,
} from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";

import { queryKeys } from "../api/queryKeys";
import { getHealth, getSnapshot, type Snapshot } from "../api/session";
import { useSession } from "../session/SessionProvider";
import { useSseCoordinator } from "../sse/SseCoordinator";
import { useLayoutStore, type ThemePreference } from "../stores/layoutStore";
import { cn, formatBeijingClock } from "../lib/utils";
import { CommandPalette } from "./CommandPalette";
import { navigationGroups, navigationItems, navigationLabelForPath } from "./navigation";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Dialog, DialogDescription, DialogSheetContent, DialogTitle } from "./ui/dialog";

const sseLabels = {
  initializing: "初始化",
  connecting: "连接中",
  connected: "实时已连接",
  reconnecting: "重连中",
  resetting: "恢复快照",
  session_required: "等待认证",
  unavailable: "实时不可用",
} as const;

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
      variant={preference === value ? "secondary" : "ghost"}
      size={showLabel ? "compact" : "iconCompact"}
      aria-label={label}
      title={label}
      aria-pressed={preference === value}
      className={cn(
        "min-w-0",
        preference === value && "border-accent/35 bg-accent-soft text-accent",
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
        "items-center rounded-[6px] border border-border p-0.5",
        showLabels ? "grid grid-cols-1 gap-1 border-0 p-0" : "flex",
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
                        "flex h-9 w-full items-center gap-2.5 rounded-[6px] px-2 text-left text-sm transition-colors",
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
  const currentPath = `${location.pathname}${location.search}`;

  function moveToTab(event: ReactKeyboardEvent<HTMLButtonElement>, index: number) {
    const key = event.key;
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
    <div className="flex h-9 shrink-0 items-stretch border-b border-border bg-sidebar">
      <div
        role="tablist"
        aria-label="应用标签页"
        className="app-scrollbar flex min-w-0 flex-1 items-stretch overflow-x-auto"
      >
        {tabs.map((tab, index) => {
          const active = currentPath === tab.path;
          return (
            <div
              key={tab.path}
              role="presentation"
              className={cn(
                "group relative flex min-w-28 max-w-52 items-center border-r border-border px-3 text-xs",
                active ? "bg-canvas text-ink" : "text-secondary hover:bg-surface-muted",
              )}
            >
              <button
                type="button"
                role="tab"
                id={`app-tab-${index}`}
                aria-controls="app-workspace"
                aria-selected={active}
                tabIndex={active ? 0 : -1}
                className="min-w-0 flex-1 truncate text-left"
                onClick={() => {
                  void navigate(tab.path);
                }}
                onKeyDown={(event) => moveToTab(event, index)}
                onContextMenu={(event) => {
                  event.preventDefault();
                  closeOtherTabs(tab.path);
                }}
                title={`${tab.title}（右键关闭其他标签）`}
              >
                {tab.title}
              </button>
              {tab.path !== "/" ? (
                <button
                  type="button"
                  aria-label={`关闭 ${tab.title}`}
                  tabIndex={-1}
                  className="ml-2 grid size-5 place-items-center rounded-[4px] text-muted opacity-70 hover:bg-surface-muted hover:text-ink group-hover:opacity-100"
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
  );
}

function StatusBar() {
  const { session } = useSession();
  const sse = useSseCoordinator();
  const snapshot = useQuery<Snapshot>({
    queryKey: queryKeys.snapshot,
    queryFn: ({ signal }) => getSnapshot(signal),
    enabled: false,
  }).data;
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    const timer = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  return (
    <footer className="flex h-7 items-center gap-4 overflow-hidden border-t border-border bg-sidebar px-3 text-[11px] text-muted">
      <span className="inline-flex items-center gap-1.5">
        <span
          aria-hidden="true"
          className={cn(
            "size-1.5 rounded-full",
            sse.status === "connected" ? "bg-success" : "bg-warning",
          )}
        />
        {sseLabels[sse.status]}
      </span>
      <span className="hidden sm:inline">
        活动任务：{snapshot?.active_tasks.length ?? "不可用"}
      </span>
      <span className="hidden md:inline">
        预算：{snapshot?.budget.revision === 0 ? "未配置" : (snapshot?.budget.currency ?? "不可用")}
      </span>
      <span className="hidden lg:inline">会话：{session?.authenticated ? "已验证" : "未验证"}</span>
      <span className="ml-auto tabular">北京时间 {formatBeijingClock(now)}</span>
    </footer>
  );
}

export function AppShell() {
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

  const healthLabel =
    healthQuery.data === undefined
      ? healthQuery.isError
        ? "服务状态未知"
        : "检查服务"
      : healthQuery.data.status === "ok"
        ? "本地服务正常"
        : "服务降级";

  return (
    <div className="grid h-screen grid-rows-[56px_minmax(0,1fr)_28px] bg-canvas text-ink">
      <header className="flex items-center gap-2 border-b border-border bg-surface px-3 sm:px-4">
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
          className="flex shrink-0 items-center gap-2"
          onClick={() => {
            void navigate("/");
          }}
        >
          <span className="grid size-8 place-items-center rounded-[7px] bg-accent text-xs font-semibold text-accent-foreground">
            FI
          </span>
          <span className="hidden text-base font-semibold tracking-tight sm:inline">FinIntel</span>
        </button>
        <button
          type="button"
          data-testid="global-search-trigger"
          onClick={() => setCommandOpen(true)}
          className="ml-2 flex h-8 min-w-0 flex-1 items-center gap-2 rounded-[6px] border border-border bg-surface-muted px-3 text-left text-xs text-muted hover:border-accent/40 sm:max-w-md"
        >
          <Search aria-hidden="true" className="size-3.5 shrink-0" />
          <span className="truncate">搜索或跳转</span>
          <span className="ml-auto hidden items-center gap-1 sm:inline-flex">
            <Command aria-hidden="true" className="size-3" />K
          </span>
        </button>
        <Button
          type="button"
          variant="ghost"
          size="compact"
          className="hidden lg:inline-flex"
          disabled
        >
          <Plus aria-hidden="true" />
          导入链接（未接入）
        </Button>
        <Badge
          className="hidden xl:inline-flex"
          title={healthQuery.data?.components
            .map((item) => `${item.name}: ${item.status}`)
            .join("\n")}
        >
          <span
            aria-hidden="true"
            className={cn(
              "size-1.5 rounded-full",
              healthQuery.data?.status === "ok" ? "bg-success" : "bg-warning",
            )}
          />
          {healthLabel}
        </Badge>
        <Button
          type="button"
          variant="ghost"
          size="iconCompact"
          aria-label="通知，尚未接入"
          title="通知中心尚未接入"
          disabled
        >
          <Bell aria-hidden="true" />
        </Button>
        <div className="hidden sm:block">
          <ThemeControls />
        </div>
        <Button
          type="button"
          variant="ghost"
          size="iconCompact"
          aria-label={logoutPending ? "正在注销" : "注销"}
          aria-busy={logoutPending}
          title={`注销 ${session?.authenticated ? "当前会话" : ""}`}
          disabled={logoutPending}
          onClick={() => void logout().catch(() => undefined)}
        >
          <LogOut aria-hidden="true" />
        </Button>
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
      <StatusBar />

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
          className="fixed top-16 right-3 z-30 max-w-sm rounded-[6px] border border-danger/30 bg-surface px-3 py-2 text-sm text-danger shadow-[var(--fi-shadow)] sm:right-4"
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
