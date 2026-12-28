import { Command, Sparkles, PanelsTopLeft } from "lucide-react";
import { useInfiniteQuery } from "@tanstack/react-query";
import {
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { isComposingKey } from "../lib/isComposingKey";
import { useNavigate } from "react-router-dom";

import { listCreators } from "../api/creators";
import { listLive } from "../api/live";
import { listTasks } from "../api/tasks";
import { formatBeijingTime } from "../lib/utils";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { liveSessionRows } from "../pages/useLiveSessions";
import { liveSourceName, liveTitle } from "../pages/live/sessionTitle";
import { platform } from "../pages/creatorConfig";
import { taskTitle, taskCenterLabels } from "../pages/taskPresentation";
import { taskDisplayState } from "../pages/taskGuidance";
import { openedTabPath, tabIdentity, useLayoutStore } from "../stores/layoutStore";
import {
  navigationLabelForPath,
  navigationItemForPath,
  visibleNavigation,
  type NavigationItem,
} from "./navigation";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogDescription,
  DialogTitle,
} from "./ui/dialog";
import { Button } from "./ui/button";
import { SearchInput } from "./ui/search-input";
import { settingsSections } from "./settingsNavigation";
import { ReadFailure } from "./ReadFailure";
import { Spinner } from "./ui/skeleton";

type Destination = Pick<
  NavigationItem,
  "title" | "icon" | "description" | "path" | "plannedDescription"
> & { keywords?: string; exactPath?: boolean };

// 直接找设置分区时必须到该分区，点击顶级“系统设置”仍恢复上次打开的位置。
const settingsDestinations: Destination[] = [
  ...settingsSections.map((section) => ({
    ...section,
    path: "/settings/" + section.key,
    exactPath: true,
  })),
  navigationItemForPath("/settings"),
];

function moveResult(event: KeyboardEvent<HTMLElement>) {
  if (
    isComposingKey(event.nativeEvent) ||
    event.altKey ||
    event.ctrlKey ||
    event.metaKey ||
    !(event.target instanceof HTMLElement)
  )
    return;
  const input = event.currentTarget.querySelector<HTMLInputElement>("[data-search-field]");
  const results = Array.from(
    event.currentTarget.querySelectorAll<HTMLButtonElement>("[data-destination]"),
  );
  const index = results.findIndex((button) => button === event.target);
  if (!input || (event.target !== input && index === -1)) return;
  if (event.key === "Enter" && event.target === input && input.value.trim() && results[0]) {
    event.preventDefault();
    results[0].click();
    return;
  }
  if (!results.length || (event.key !== "ArrowDown" && event.key !== "ArrowUp")) return;
  event.preventDefault();
  const next =
    event.key === "ArrowDown" ? index + 1 : index === -1 ? results.length - 1 : index - 1;
  (results[next] ?? input).focus();
}

function ResultButton({
  children,
  description,
  icon,
  onClick,
}: {
  children: ReactNode;
  description: ReactNode;
  icon?: ReactNode;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      data-destination=""
      onClick={onClick}
      className="flex w-full items-center gap-3 rounded-control px-3 py-2 text-left hover:bg-surface-muted focus-visible:bg-accent-soft"
    >
      {icon}
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium text-ink">{children}</span>
        <span className="block truncate text-xs text-muted">{description}</span>
      </span>
    </button>
  );
}

// D03-02 首批每组展示五条，主动加载更多沿用原有分页大小。
function resultLimit(cursor: string | null) {
  return cursor ? 6 : 5;
}

function uniqueResults<T extends { id: string }>(items: T[]) {
  return [...new Map(items.map((item) => [item.id, item])).values()];
}

function ResultSection({
  title,
  children,
  results,
}: {
  title: string;
  children: ReactNode;
  results?: {
    data: { pages: readonly unknown[] } | undefined;
    hasNextPage: boolean;
    isFetching: boolean;
    isFetchingNextPage: boolean;
    isFetchNextPageError: boolean;
    fetchNextPage: () => Promise<unknown>;
  };
}) {
  const list = useRef<HTMLUListElement>(null);
  const pending = useRef<{ button: HTMLButtonElement; count: number } | null>(null);
  const pageCount = results?.data?.pages.length;
  useLayoutEffect(() => {
    const request = pending.current;
    if (!request || results?.isFetchingNextPage) return;
    pending.current = null;
    if (results?.isFetchNextPageError) return;
    // 末页会卸载“更多”。仅延续本组的键盘操作，不能抢回已移到别处的焦点。
    const { button, count } = request;
    if (
      document.activeElement !== button &&
      (button.isConnected || document.activeElement !== document.body)
    )
      return;
    const items = list.current?.querySelectorAll<HTMLButtonElement>("[data-destination]");
    if (items?.length) (items[count] ?? items[items.length - 1])?.focus();
  }, [pageCount, results?.isFetchingNextPage, results?.isFetchNextPageError]);

  return (
    <section aria-label={title} className="space-y-1">
      <h3 className="px-3 pt-2 text-[11px] font-medium tracking-wide text-muted">{title}</h3>
      <ul ref={list} className="space-y-0.5">
        {children}
      </ul>
      {results?.hasNextPage && (
        <div className="px-3 py-1 text-xs">
          {results.isFetchNextPageError && (
            <span role="alert" className="mr-2 text-danger">
              加载失败
            </span>
          )}
          <button
            type="button"
            className="py-1 font-medium text-accent hover:underline aria-disabled:opacity-60"
            aria-disabled={results.isFetching}
            onClick={(event) => {
              if (results.isFetching) return;
              pending.current =
                event.detail === 0 && list.current
                  ? { button: event.currentTarget, count: list.current.childElementCount }
                  : null;
              void results.fetchNextPage();
            }}
          >
            {results.isFetchingNextPage
              ? "正在加载…"
              : results.isFetchNextPageError
                ? "重试加载"
                : `显示更多${title}`}
          </button>
        </div>
      )}
    </section>
  );
}

export function CommandPalette({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [query, setQuery] = useState("");
  const trigger = useRef<HTMLElement | null>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [background, setBackground] = useState(false);
  const [notice, setNotice] = useState("");
  function reset() {
    setQuery("");
    setBackground(false);
    setNotice("");
  }
  function changeQuery(next: string) {
    setQuery(next);
    setNotice("");
  }
  const showPlanned = useLayoutStore((state) => state.showPlanned);
  const navigate = useNavigate();
  const normalized = query.trim().toLocaleLowerCase("zh-CN");
  const serverQuery = useDebouncedValue(query.trim(), 180);
  const waitingForQuery = open && normalized.length > 0 && query.trim() !== serverQuery;
  const enabled = open && normalized.length > 0 && serverQuery.length > 0 && !waitingForQuery;
  // 同一资源各关键词沿用列表的失权清理及删除失效通知，搜索结果仍独立分页。
  // 离开关键词或关闭浮层就释放该组的续页，重开不能将历史翻页当作首批。
  const paging = {
    initialPageParam: null as string | null,
    enabled,
    retry: false,
    staleTime: 10_000,
    gcTime: 0,
  };
  const creators = useInfiniteQuery({
    queryKey: ["creators", "list", "command-search", { q: serverQuery }],
    ...paging,
    queryFn: ({ signal, pageParam }) =>
      listCreators(pageParam, signal, serverQuery, resultLimit(pageParam)),
    getNextPageParam: (page) => page.next_cursor,
  });
  const live = useInfiniteQuery({
    queryKey: ["live", "list", "command-search", { q: serverQuery }],
    ...paging,
    queryFn: ({ signal, pageParam }) =>
      listLive(pageParam, signal, { q: serverQuery, limit: resultLimit(pageParam) }),
    getNextPageParam: (page) => page.next_cursor,
  });
  const tasks = useInfiniteQuery({
    queryKey: ["tasks", "list", "command-search", { q: serverQuery }],
    ...paging,
    queryFn: ({ signal, pageParam }) =>
      listTasks({
        q: serverQuery,
        limit: resultLimit(pageParam),
        signal,
        ...(pageParam ? { cursor: pageParam } : {}),
      }),
    getNextPageParam: (page) => page.next_cursor,
  });
  const filtered = useMemo(() => {
    const entries = visibleNavigation(showPlanned);
    const destinations: Destination[] = [
      ...entries.filter((item) => !item.plannedDescription && item.path !== "/settings"),
      ...settingsDestinations,
      ...entries.filter((item) => item.plannedDescription),
    ];
    if (!normalized) return destinations;
    return destinations
      .filter(
        (item) =>
          item.title.toLocaleLowerCase("zh-CN").includes(normalized) ||
          item.description.toLocaleLowerCase("zh-CN").includes(normalized) ||
          item.keywords?.toLowerCase().includes(normalized),
      )
      .sort((a, b) => Number(b.title === query.trim()) - Number(a.title === query.trim()));
  }, [normalized, query, showPlanned]);
  const creatorItems = enabled
    ? uniqueResults(
        creators.data?.pages.flatMap((page) =>
          page.items.map((creator) => ({
            ...creator,
            accounts: page.accounts?.filter((account) => account.creator_id === creator.id),
          })),
        ) ?? [],
      )
    : [];
  const liveItems = enabled ? liveSessionRows(live.data?.pages ?? []) : [];
  const taskItems = enabled
    ? uniqueResults(tasks.data?.pages.flatMap((page) => page.items) ?? [])
    : [];
  const busy =
    waitingForQuery || (enabled && (creators.isFetching || live.isFetching || tasks.isFetching));
  const failures = [
    { name: "博主搜索", result: creators },
    { name: "直播搜索", result: live },
    { name: "任务搜索", result: tasks },
  ].filter(({ result }) => enabled && result.isError && !result.isFetchNextPageError);
  const empty =
    normalized.length > 0 &&
    !filtered.length &&
    !creatorItems.length &&
    !liveItems.length &&
    !taskItems.length &&
    !(enabled && (creators.hasNextPage || live.hasNextPage || tasks.hasNextPage));

  function select(path: string, exactPath = false) {
    if (background) {
      const key = tabIdentity(path);
      const state = useLayoutStore.getState();
      const existing = state.tabs.find((item) => tabIdentity(item.path) === key);
      if (existing) {
        setNotice(
          exactPath && existing.path.split("?")[0] !== path
            ? "系统设置已打开。关闭后台打开模式可切换分区。"
            : "标签已打开，已保留原来的位置。",
        );
        return;
      }
      const title = navigationLabelForPath(key);
      state.openBackgroundTab({ path, title });
      setNotice(
        useLayoutStore.getState().tabs.some((item) => tabIdentity(item.path) === key)
          ? "已在后台打开" + title
          : "此结果无法在后台打开。",
      );
      return;
    }
    trigger.current = null;
    void navigate(exactPath ? path : openedTabPath(path));
    onOpenChange(false);
    reset();
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) reset();
      }}
    >
      <DialogContent
        variant="search"
        ref={panel}
        onOpenAutoFocus={(event) => {
          const previous = document.activeElement;
          trigger.current = previous instanceof HTMLElement ? previous : null;
          event.preventDefault();
          panel.current?.querySelector<HTMLInputElement>("[data-search-field]")?.focus();
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          const previous = trigger.current;
          if (!previous?.isConnected || previous.closest('[aria-hidden="true"], [inert]')) return;
          if (document.activeElement === document.body) previous.focus({ preventScroll: true });
        }}
        onKeyDown={moveResult}
        onEscapeKeyDown={(event) => {
          if (isComposingKey(event)) {
            event.preventDefault();
          } else if (query) {
            event.preventDefault();
            changeQuery("");
            panel.current?.querySelector<HTMLInputElement>("[data-search-field]")?.focus();
          }
        }}
      >
        <DialogHeader>
          <DialogTitle icon={Command}>全局搜索</DialogTitle>
          <DialogDescription>搜索页面、博主、直播或任务。暂不支持搜索正文。</DialogDescription>
          <div className="mt-3 flex items-center gap-2">
            <SearchInput
              value={query}
              onChange={changeQuery}
              placeholder="搜索页面、博主、直播或任务…"
              label="全局搜索关键词"
            />
            {busy && <Spinner label="正在搜索" className="shrink-0 text-accent" />}
          </div>
          <div className="mt-1 flex items-center justify-between gap-2">
            <Button
              variant="ghost"
              size="compact"
              aria-pressed={background}
              className="shrink-0 px-2 pointer-coarse:h-11 aria-pressed:bg-accent-soft aria-pressed:text-accent"
              onClick={() => {
                setBackground(!background);
                setNotice("");
              }}
            >
              <PanelsTopLeft aria-hidden />
              后台打开
            </Button>
            <span role="status" className="text-xs text-secondary">
              {notice ||
                (background ? (
                  "选中结果后停留在这里"
                ) : (
                  <span className="hidden sm:inline">↑ ↓ 选择 · Enter 打开 · Esc 清空或关闭</span>
                ))}
            </span>
          </div>
        </DialogHeader>
        <DialogBody key={normalized} className="space-y-2">
          {filtered.length > 0 && (
            <ResultSection title={normalized ? "页面" : "导航入口"}>
              {filtered.map((item, index) => {
                const Icon = item.icon;
                const available = !item.plannedDescription;
                return (
                  <li
                    key={`${query}-${item.path}`}
                    className="fi-command-item"
                    style={{ animationDelay: `${Math.min(index, 8) * 18}ms` }}
                  >
                    <ResultButton
                      icon={<Icon aria-hidden="true" className="size-4 text-secondary" />}
                      description={item.description}
                      onClick={() => select(item.path, item.exactPath)}
                    >
                      <span className="flex items-center gap-2">
                        {item.title}
                        {!available ? (
                          <span className="rounded-full border border-border px-1.5 text-[10px] font-normal leading-4 text-muted">
                            规划中
                          </span>
                        ) : null}
                      </span>
                    </ResultButton>
                  </li>
                );
              })}
            </ResultSection>
          )}
          {enabled && (creatorItems.length > 0 || creators.hasNextPage) && (
            <ResultSection title="博主" results={creators}>
              {creatorItems.map((creator) => {
                const { accounts } = creator;
                return (
                  <li key={creator.id} className="fi-command-item">
                    <ResultButton
                      description={
                        accounts?.length
                          ? accounts
                              .map(
                                (account) =>
                                  `${platform[account.platform]} · ${account.platform_nickname ?? account.external_id}`,
                              )
                              .join(" / ")
                          : "博主档案"
                      }
                      onClick={() => select(`/creators/${creator.id}`)}
                    >
                      {creator.name}
                    </ResultButton>
                  </li>
                );
              })}
            </ResultSection>
          )}
          {enabled && (liveItems.length > 0 || live.hasNextPage) && (
            <ResultSection title="直播场次" results={live}>
              {liveItems.map((session) => (
                <li key={session.id} className="fi-command-item">
                  <ResultButton
                    description={`${platform[session.platform]} · ${liveSourceName(session)} · ${formatBeijingTime(session.started_at ?? session.detected_at)} · #${session.id.slice(0, 8)}`}
                    onClick={() => select(`/live/${session.id}`)}
                  >
                    {liveTitle(session)}
                  </ResultButton>
                </li>
              ))}
            </ResultSection>
          )}
          {enabled && (taskItems.length > 0 || tasks.hasNextPage) && (
            <ResultSection title="任务" results={tasks}>
              {taskItems.map((task) => (
                <li key={task.id} className="fi-command-item">
                  <ResultButton
                    description={[
                      task.context?.platform && platform[task.context.platform],
                      formatBeijingTime(task.updated_at),
                      taskCenterLabels[taskDisplayState(task)],
                      "#" + task.id.slice(0, 8),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                    onClick={() => select(`/tasks/${task.id}`)}
                  >
                    {[
                      task.context?.creator_name,
                      task.context?.content_title,
                      taskTitle(task.kind, task.stage),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </ResultButton>
                </li>
              ))}
            </ResultSection>
          )}
          {busy && !creatorItems.length && !liveItems.length && !taskItems.length && (
            <p role="status" className="px-3 py-4 text-center text-xs text-muted">
              正在搜索博主、直播场次和任务…
            </p>
          )}
          {failures.map(({ name, result }) => (
            <div key={name} className="px-3 py-1">
              <ReadFailure
                name={name}
                message={name + "暂不可用"}
                stale={result.isRefetchError && !!result.data}
                retrying={result.isFetching}
                retry={() => void result.refetch()}
              />
            </div>
          ))}
          {empty && !busy && failures.length === 0 && (
            <div className="flex flex-col items-center gap-2 px-4 py-10 text-center text-sm text-secondary">
              <Sparkles aria-hidden="true" className="size-5 text-muted" />
              没有匹配的页面、博主、直播场次或任务。
            </div>
          )}
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
