import { useEffect, useMemo, useRef } from "react";
import { History, Radio, Search, X } from "lucide-react";
import { Link } from "react-router-dom";
import { useLiveMonitors } from "./useLiveMonitors";
import { liveSessionRows, useLiveSessions } from "./useLiveSessions";
import { PageHeader } from "../components/PageHeader";
import { PanelHeader, PanelTitle } from "../components/PanelHeader";
import { EmptyState } from "../components/states";
import { Input } from "../components/ui/input";
import { Button } from "../components/ui/button";
import { RowSkeletons } from "../components/Loading";
import { ReadFailure } from "../components/ReadFailure";
import { RefreshLine } from "../components/ui/skeleton";
import { SessionColumns, SessionRecordRow, LiveMonitorRecordRow } from "./live/SessionInfo";
import { liveSourceName } from "./live/sessionTitle";
import { matchesLiveSession } from "./live/sessionPresentation";
import { platform } from "./creatorConfig";
import { formatBeijingTime } from "../lib/utils";
import type { ApiSchemas } from "../api/client";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { useTabState } from "../stores/tabState";

type Session = ApiSchemas["LiveSession"];

function sourceKey(row: Pick<Session, "creator_id" | "platform">) {
  return row.creator_id + "/" + row.platform;
}

function matches(query: string, values: (string | null | undefined)[]) {
  return query
    .split(/\s+/)
    .every((term) => values.some((value) => value?.toLocaleLowerCase("zh-CN").includes(term)));
}

function startOfDay(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return undefined;
  const time = Date.parse(value + "T00:00:00+08:00");
  return Number.isFinite(time) ? new Date(time).toISOString() : undefined;
}

function endOfDayExclusive(value: string) {
  const start = startOfDay(value);
  return start === undefined ? undefined : new Date(Date.parse(start) + 86_400_000).toISOString();
}

export function OverviewPage() {
  const monitors = useLiveMonitors();
  const [search, setSearch] = useTabState("overview.search", "");
  const [site, setSite] = useTabState<"all" | Session["platform"]>("overview.site", "all");
  const [fromDate, setFromDate] = useTabState("overview.fromDate", "");
  const [toDate, setToDate] = useTabState("overview.toDate", "");
  const query = search.trim().toLocaleLowerCase("zh-CN");
  const serverQuery = useDebouncedValue(search.trim(), 220);
  const invalidRange = !!fromDate && !!toDate && fromDate > toDate;
  const from = invalidRange ? undefined : startOfDay(fromDate);
  const to = invalidRange ? undefined : endOfDayExclusive(toDate);
  const dateFilterActive = !!fromDate || !!toDate;
  const activeSessions = useLiveSessions();
  const sessions = useLiveSessions({
    q: serverQuery,
    ...(from ? { from } : {}),
    ...(to ? { to } : {}),
  });
  const rows = useMemo(() => liveSessionRows(sessions.data?.pages ?? []), [sessions.data]);
  const activeRows = useMemo(
    () => liveSessionRows(activeSessions.data?.pages ?? []),
    [activeSessions.data],
  );
  const names = new Map(monitors.data?.map((monitor) => [sourceKey(monitor), monitor.name]));
  // 当前账号的确认开播状态决定直播区，只有实际存在的有效场次才链接到详情。
  const active = new Map<string, Session>();
  for (const row of activeRows) {
    const key = sourceKey(row);
    if (
      !active.has(key) &&
      row.session_state === "ACTIVE" &&
      !row.ended_at &&
      row.platform_state === "LIVE"
    )
      active.set(key, row);
  }
  const liveMonitors = (monitors.data ?? []).filter((monitor) => monitor.state === "LIVE");
  const featuredIds = new Set(liveMonitors.map((monitor) => active.get(sourceKey(monitor))?.id));
  const live = liveMonitors.filter((monitor) => {
    const session = active.get(sourceKey(monitor));
    return (
      (site === "all" || monitor.platform === site) &&
      (session
        ? matchesLiveSession(session, query, monitor.name, monitor.platform_nickname)
        : matches(query, [
            monitor.name,
            liveSourceName(monitor),
            platform[monitor.platform],
            monitor.platform,
            "直播中",
          ]))
    );
  });
  const groups = new Map<string, Session[]>();
  for (const row of rows) {
    if (
      featuredIds.has(row.id) ||
      (site !== "all" && row.platform !== site) ||
      !matchesLiveSession(row, query, names.get(sourceKey(row)))
    )
      continue;
    const date = formatBeijingTime(row.detected_at).slice(0, 10);
    const group = groups.get(date) ?? [];
    group.push(row);
    groups.set(date, group);
  }

  const sentinel = useRef<HTMLDivElement>(null);
  const { hasNextPage, isFetching, isFetchingNextPage, isFetchNextPageError, fetchNextPage } =
    sessions;
  useEffect(() => {
    if (
      !sentinel.current ||
      !hasNextPage ||
      isFetching ||
      isFetchNextPageError ||
      query ||
      site !== "all" ||
      dateFilterActive ||
      typeof IntersectionObserver === "undefined"
    )
      return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting))
          void fetchNextPage({ cancelRefetch: false });
      },
      { rootMargin: "240px" },
    );
    observer.observe(sentinel.current);
    return () => observer.disconnect();
  }, [hasNextPage, isFetching, isFetchNextPageError, fetchNextPage, query, site, dateFilterActive]);

  return (
    <div className="@container space-y-5" data-testid="overview-page">
      <PageHeader description="浏览直播与近期记录" />
      <div className="relative">
        <Search
          className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted"
          aria-hidden
        />
        <Input
          type="search"
          aria-label="搜索总览"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="搜索标题、昵称、ID、平台、时间或状态"
          title="搜索已加载的直播标题、平台昵称、博主名、场次 ID、平台、时间、状态、时长或 AI 提示"
          className="h-10 pr-10 pl-10 [&::-webkit-search-cancel-button]:hidden"
        />
        {search && (
          <button
            type="button"
            aria-label="清空搜索"
            onClick={() => setSearch("")}
            className="absolute right-2 top-1/2 grid size-8 -translate-y-1/2 place-items-center rounded-md text-muted hover:bg-surface-muted"
          >
            <X className="size-4" aria-hidden />
          </button>
        )}
      </div>

      {(live.length > 0 || monitors.isPending || monitors.isError) && (
        <section aria-label="正在直播" className="@container surface-panel relative min-w-0">
          <RefreshLine active={monitors.isRefetching} />
          <PanelTitle
            icon={Radio}
            title="正在直播"
            link={{ to: "/live", label: "查看全部" }}
            summary={
              live.length > 0 && (
                <span className="text-xs tabular-nums text-secondary">{live.length} 个直播中</span>
              )
            }
          />
          {monitors.isError && (
            <div className="p-4">
              <ReadFailure
                name="直播监控"
                stale={monitors.isRefetchError}
                message={monitors.data ? "刷新失败，以下为上次监控结果" : "暂时无法读取直播监控"}
                retry={() => void monitors.refetch()}
                retrying={monitors.isFetching}
              />
            </div>
          )}
          {(monitors.isPending || live.length > 0) && (
            <div className="divide-y divide-border">
              <SessionColumns />
              {monitors.isPending && (
                <RowSkeletons label="正在读取直播监控" rows={2} layout="live" />
              )}
              {live.map((monitor) => {
                const session = active.get(sourceKey(monitor));
                return session ? (
                  <SessionRecordRow key={monitor.account_id} session={session} />
                ) : (
                  <LiveMonitorRecordRow key={monitor.account_id} monitor={monitor} />
                );
              })}
            </div>
          )}
        </section>
      )}

      <section aria-label="近期直播" className="@container surface-panel relative min-w-0">
        <RefreshLine active={sessions.isRefetching} />
        <PanelHeader
          icon={History}
          title="近期直播"
          link={{ to: "/live", label: "查看全部" }}
          filterLabel="筛选直播平台"
          options={
            [
              ["all", "全部平台"],
              ["bilibili", platform.bilibili],
              ["douyin", platform.douyin],
            ] as const
          }
          value={site}
          onChange={setSite}
          tools={
            <div className="flex flex-wrap items-center gap-2" aria-label="日期范围筛选">
              <label className="flex items-center gap-1.5 text-xs text-secondary">
                开始日期
                <Input
                  type="date"
                  aria-label="开始日期"
                  value={fromDate}
                  max={toDate || undefined}
                  className="h-9 w-36 text-xs"
                  onChange={(event) => setFromDate(event.target.value)}
                />
              </label>
              <span aria-hidden className="text-xs text-muted">
                至
              </span>
              <label className="flex items-center gap-1.5 text-xs text-secondary">
                结束日期
                <Input
                  type="date"
                  aria-label="结束日期"
                  value={toDate}
                  min={fromDate || undefined}
                  className="h-9 w-36 text-xs"
                  onChange={(event) => setToDate(event.target.value)}
                />
              </label>
              {dateFilterActive && (
                <Button
                  size="iconCompact"
                  variant="ghost"
                  aria-label="清空日期范围"
                  onClick={() => {
                    setFromDate("");
                    setToDate("");
                  }}
                >
                  <X aria-hidden />
                </Button>
              )}
            </div>
          }
        />
        {invalidRange && (
          <p
            role="alert"
            className="border-t border-warning/20 bg-warning/5 px-4 py-2 text-xs text-warning"
          >
            开始日期晚于结束日期，日期范围尚未应用。
          </p>
        )}
        {sessions.isError && !sessions.isFetchNextPageError && (
          <div className="border-t border-border p-4">
            <ReadFailure
              name="直播记录"
              stale={!!sessions.data}
              retry={() => void sessions.refetch()}
              retrying={sessions.isFetching}
            />
          </div>
        )}
        {sessions.isPending ? (
          <div className="mt-3 divide-y divide-border border-t border-border">
            <SessionColumns />
            <RowSkeletons label="正在读取直播记录" rows={4} layout="live" />
          </div>
        ) : (
          sessions.data &&
          groups.size === 0 && (
            <EmptyState
              title={
                query || site !== "all" || dateFilterActive
                  ? "已加载记录中没有匹配的直播"
                  : rows.length
                    ? "暂无其他直播记录"
                    : "暂无直播记录"
              }
              description={
                query || site !== "all" || dateFilterActive
                  ? "请尝试其他关键词或筛选条件。"
                  : rows.length
                    ? "开播场次已在正在直播中展示。"
                    : "发现直播并创建会话后，会在这里显示。"
              }
              action={
                !query && site === "all" && !dateFilterActive && !rows.length ? (
                  <Link to="/creators" className="text-xs text-accent hover:underline">
                    管理关注的博主
                  </Link>
                ) : undefined
              }
            />
          )
        )}
        {groups.size > 0 && (
          <div className="mt-3 divide-y divide-border border-t border-border">
            <SessionColumns />
            {[...groups].map(([date, items]) => (
              <div key={date} className="divide-y divide-border">
                <h3 className="px-4 py-2 text-xs font-medium tabular-nums text-secondary">
                  {date}
                </h3>
                {items.map((row) => (
                  <SessionRecordRow key={row.id} session={row} />
                ))}
              </div>
            ))}
          </div>
        )}
        {sessions.isFetchNextPageError && (
          <div className="p-3">
            <ReadFailure
              name="更多直播记录"
              retry={() => void sessions.fetchNextPage()}
              retrying={sessions.isFetchingNextPage}
            />
          </div>
        )}
        {hasNextPage && !sessions.isFetchNextPageError && (
          <div
            ref={sentinel}
            className="flex flex-wrap items-center justify-between gap-3 border-t border-border px-4 py-3 text-xs text-muted sm:px-5"
          >
            <span>
              {query || dateFilterActive ? "继续加载更多匹配记录" : "继续加载更早的直播记录"}
            </span>
            <Button
              variant="ghost"
              size="compact"
              disabled={isFetching}
              loading={isFetchingNextPage}
              loadingLabel="正在加载"
              onClick={() => void fetchNextPage({ cancelRefetch: false })}
            >
              加载更多直播记录
            </Button>
          </div>
        )}
      </section>
    </div>
  );
}
