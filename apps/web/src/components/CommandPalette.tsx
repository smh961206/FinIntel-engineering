import { Command, Search, Sparkles } from "lucide-react";
import { useInfiniteQuery } from "@tanstack/react-query";
import { useMemo, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";

import { listCreators } from "../api/creators";
import { listLive } from "../api/live";
import { listTasks } from "../api/tasks";
import { formatBeijingTime } from "../lib/utils";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { liveSessionRows } from "../pages/useLiveSessions";
import { liveSourceName, liveTitle } from "../pages/live/sessionTitle";
import { platform } from "../pages/creatorConfig";
import { taskTitle } from "../pages/taskPresentation";
import { taskStateLabels } from "./taskStatus";
import { openedTabPath, useLayoutStore } from "../stores/layoutStore";
import { navigationAvailable, visibleNavigation } from "./navigation";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogDescription,
  DialogTitle,
} from "./ui/dialog";
import { Input } from "./ui/input";
import { Spinner } from "./ui/skeleton";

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
      onClick={onClick}
      className="flex w-full items-center gap-3 rounded-[6px] px-3 py-2 text-left hover:bg-surface-muted"
    >
      {icon}
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium text-ink">{children}</span>
        <span className="block truncate text-xs text-muted">{description}</span>
      </span>
    </button>
  );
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
    hasNextPage: boolean;
    isFetching: boolean;
    isFetchingNextPage: boolean;
    isFetchNextPageError: boolean;
    fetchNextPage: () => Promise<unknown>;
  };
}) {
  return (
    <section aria-label={title} className="space-y-1">
      <h3 className="px-3 pt-2 text-[11px] font-medium tracking-wide text-muted">{title}</h3>
      <ul className="space-y-0.5">{children}</ul>
      {results?.hasNextPage && (
        <div className="px-3 py-1 text-xs">
          {results.isFetchNextPageError && (
            <span role="alert" className="mr-2 text-danger">
              加载失败
            </span>
          )}
          <button
            type="button"
            className="py-1 font-medium text-accent hover:underline disabled:opacity-60"
            disabled={results.isFetching}
            onClick={() => void results.fetchNextPage()}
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
  const showPlanned = useLayoutStore((state) => state.showPlanned);
  const navigate = useNavigate();
  const normalized = query.trim().toLocaleLowerCase("zh-CN");
  const serverQuery = useDebouncedValue(query.trim(), 180);
  const waitingForQuery = open && normalized.length > 0 && query.trim() !== serverQuery;
  const enabled = open && normalized.length > 0 && serverQuery.length > 0 && !waitingForQuery;
  const creators = useInfiniteQuery({
    queryKey: ["command-search", "creators", serverQuery],
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) => listCreators(pageParam, signal, serverQuery, 6),
    getNextPageParam: (page) => page.next_cursor,
    enabled,
    retry: false,
    staleTime: 10_000,
  });
  const live = useInfiniteQuery({
    queryKey: ["command-search", "live", serverQuery],
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) => listLive(pageParam, signal, { q: serverQuery, limit: 6 }),
    getNextPageParam: (page) => page.next_cursor,
    enabled,
    retry: false,
    staleTime: 10_000,
  });
  const tasks = useInfiniteQuery({
    queryKey: ["command-search", "tasks", serverQuery],
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) =>
      listTasks({ q: serverQuery, limit: 6, signal, ...(pageParam ? { cursor: pageParam } : {}) }),
    getNextPageParam: (page) => page.next_cursor,
    enabled,
    retry: false,
    staleTime: 10_000,
  });
  const filtered = useMemo(() => {
    const entries = visibleNavigation(showPlanned);
    if (!normalized) return entries;
    return entries.filter(
      (item) =>
        item.title.toLocaleLowerCase("zh-CN").includes(normalized) ||
        item.description.toLocaleLowerCase("zh-CN").includes(normalized) ||
        item.keywords?.toLocaleLowerCase("zh-CN").includes(normalized),
    );
  }, [normalized, showPlanned]);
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
  const failed =
    enabled &&
    [creators, live, tasks].some((result) => result.isError && !result.isFetchNextPageError);
  const empty =
    normalized.length > 0 &&
    !filtered.length &&
    !creatorItems.length &&
    !liveItems.length &&
    !taskItems.length &&
    !(enabled && (creators.hasNextPage || live.hasNextPage || tasks.hasNextPage));

  function select(path: string) {
    void navigate(openedTabPath(path));
    onOpenChange(false);
    setQuery("");
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) setQuery("");
      }}
    >
      <DialogContent variant="search">
        <DialogHeader>
          <DialogTitle icon={Command}>全局搜索</DialogTitle>
          <DialogDescription>
            搜索并跳转页面、博主、直播场次或任务。情报、内容与知识库搜索 API
            尚未接入，当前不会返回或模拟业务结果。
          </DialogDescription>
          <div className="relative mt-4">
            <Search
              aria-hidden="true"
              className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted"
            />
            <Input
              autoFocus
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  onOpenChange(false);
                  setQuery("");
                }
              }}
              placeholder="搜索页面、博主、直播或任务…"
              aria-label="全局搜索关键词"
              className="px-9"
            />
            {busy && (
              <Spinner
                label="正在搜索"
                className="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 text-accent"
              />
            )}
          </div>
        </DialogHeader>
        <DialogBody key={normalized} className="space-y-2">
          {filtered.length > 0 && (
            <ResultSection title={normalized ? "页面" : "导航入口"}>
              {filtered.map((item, index) => {
                const Icon = item.icon;
                const available = navigationAvailable(item.path);
                return (
                  <li
                    key={`${query}-${item.path}`}
                    className="fi-command-item"
                    style={{ animationDelay: `${Math.min(index, 8) * 18}ms` }}
                  >
                    <ResultButton
                      icon={<Icon aria-hidden="true" className="size-4 text-secondary" />}
                      description={item.description}
                      onClick={() => select(item.path)}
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
                    description={`${taskStateLabels[task.state]} · #${task.id.slice(0, 8)} · ${formatBeijingTime(task.updated_at)}`}
                    onClick={() => select(`/tasks/${task.id}`)}
                  >
                    {taskTitle(task.kind, task.stage)}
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
          {failed && (
            <p role="alert" className="px-3 py-4 text-center text-xs text-danger">
              {creatorItems.length || liveItems.length || taskItems.length
                ? "部分业务搜索暂不可用，当前仅显示已成功返回的结果。"
                : "业务搜索暂不可用，请检查本地 API 后重试。"}
            </p>
          )}
          {empty && !busy && !failed && (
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
