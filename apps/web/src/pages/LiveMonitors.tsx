import { EmptyState } from "../components/states";
import { Pagination } from "../components/Pagination";
import { usePagination } from "../lib/usePagination";
import { ReadFailure } from "../components/ReadFailure";
import { usePlatformAuthPanel } from "../components/platformAuthContext";
import { LiveHint } from "./live/LiveHint";
import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef } from "react";
import { RowSkeletons } from "../components/Loading";
import { RefreshLine } from "../components/ui/skeleton";
import { PanelHeader } from "../components/PanelHeader";
import { ChevronDown, Clock3, ListFilter, Radio } from "lucide-react";
import { StatusBadge } from "../components/ui/badge";
import { listCreators } from "../api/creators";
import { platform, root } from "./creatorConfig";
import { Avatar, PlatformBadge } from "./creatorUi";
import { Button } from "../components/ui/button";
import type { useLiveMonitors } from "./useLiveMonitors";
import { Link, useLocation } from "react-router-dom";
import type { ApiSchemas } from "../api/client";
import { formatBeijingTime, cn } from "../lib/utils";
import { liveSourceName } from "./live/sessionTitle";

type Monitor = ApiSchemas["LiveMonitor"];
const reasons: Record<NonNullable<Monitor["reason"]>, string> = {
  PENDING: "等待首次检测",
  STALE: "检测结果已过期",
  AUTH: "请检查平台授权",
  AUTH_CHECKING: "平台正在复核身份，完成后自动恢复检测",
  BINDING: "请核验直播间",
  LIMITED: "平台限频",
  VERIFY: "等待授权验证",
  ERROR: "检测失败",
  PAUSED: "检测已暂停",
};
const badgeReasons: Record<NonNullable<Monitor["reason"]>, string> = {
  PENDING: "待检测",
  STALE: "结果过期",
  AUTH: "待授权",
  AUTH_CHECKING: "授权复核中",
  BINDING: "待核验",
  LIMITED: "平台限频",
  VERIFY: "待验证",
  ERROR: "检测失败",
  PAUSED: "检测暂停",
};
const labels = { LIVE: "直播中", OFFLINE: "未开播", UNKNOWN: "状态未知" };

export function MonitorStatus({ monitor: m }: { monitor: Monitor }) {
  const detail = m.reason ? reasons[m.reason] : m.state === "UNKNOWN" ? labels.UNKNOWN : null;
  const badgeText =
    m.reason === "ERROR" && m.next_poll_at
      ? "检测待重试"
      : m.reason
        ? badgeReasons[m.reason]
        : labels[m.state];
  const badge = (
    <StatusBadge
      data-testid={`monitor-status-${m.account_id}`}
      tone={m.state === "LIVE" ? "success" : m.state === "UNKNOWN" ? "warning" : "neutral"}
    >
      {badgeText}
    </StatusBadge>
  );
  if (!detail) return badge;
  const retry = m.reason === "LIMITED" || m.reason === "ERROR";
  return (
    <LiveHint
      className="rounded-full hover:bg-warning/10"
      description={
        <>
          {detail}
          {m.failure_detail && " · " + m.failure_detail}
          {!!m.consecutive_failures && ` · 连续失败 ${m.consecutive_failures} 次`}
          {retry && m.next_poll_at && " · " + formatBeijingTime(m.next_poll_at) + " 后重试"}{" "}
          <span className="block">
            最近检测 {m.checked_at ? formatBeijingTime(m.checked_at, "exact") : "暂无记录"}
          </span>{" "}
          <span className="block">
            最近成功{" "}
            {m.last_success_at ? formatBeijingTime(m.last_success_at, "exact") : "暂无记录"}
          </span>
        </>
      }
    >
      {badge}
    </LiveHint>
  );
}

interface RecordFilter {
  selected: (monitor: Monitor) => boolean;
  choose: (monitor: Monitor, name: string) => void;
}

function MonitorRow({
  monitor: m,
  nickname,
  records,
}: {
  monitor: Monitor;
  nickname: string | null;
  records: RecordFilter | undefined;
}) {
  const name = liveSourceName({ platform_nickname: nickname });
  const filterName = nickname || m.name;
  const accountLabel = `${filterName} · ${platform[m.platform]}`;
  const { setPanel } = usePlatformAuthPanel();
  return (
    <div
      className={cn(
        "group relative flex min-w-0 items-center gap-2 bg-surface px-3 @[340px]:gap-3 @[340px]:px-4 py-3 transition-colors interactive-row",
        records?.selected(m) && "bg-accent-soft hover:bg-accent-soft focus-within:bg-accent-soft",
        !records && "rounded-lg",
      )}
    >
      <Avatar
        creator={{ id: m.creator_id, active: true, name: filterName }}
        accounts={[{ id: m.account_id, creator_id: m.creator_id, platform: m.platform }]}
      />
      <div className="min-w-0 flex-1">
        <div className="flex items-center justify-between gap-1.5">
          <Link
            to={"/creators/" + m.creator_id + "#account-" + m.account_id}
            title={accountLabel + " · 监控设置"}
            aria-description="监控设置"
            className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-sm after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-inset focus-visible:after:ring-accent"
          >
            <span className="flex min-w-0 items-center gap-1.5">
              <span className="truncate font-semibold group-hover:text-accent">{name}</span>
              <span className="relative z-10 inline-flex shrink-0 [&_svg]:size-4">
                <PlatformBadge kind={m.platform} />
              </span>
            </span>
          </Link>
          <div className="shrink-0">
            <MonitorStatus monitor={m} />
          </div>
        </div>
        <div className="mt-1 flex flex-wrap items-center justify-between gap-1 text-xs tabular-nums text-muted">
          <span>
            <span className={cn(records && "sr-only")}>最近检测 </span>
            {records && <Clock3 aria-hidden className="mr-1 inline size-3.5 align-text-bottom" />}
            {m.checked_at ? (
              <time
                dateTime={m.checked_at}
                title={"最近检测 " + formatBeijingTime(m.checked_at, "exact")}
              >
                {formatBeijingTime(m.checked_at)}
              </time>
            ) : (
              "暂无记录"
            )}
          </span>
          {m.reason === "AUTH" && (
            <Button
              type="button"
              variant="ghost"
              size="compact"
              className="relative z-10 text-accent"
              aria-label={"查看授权 · " + accountLabel}
              onClick={() => setPanel(m.platform)}
            >
              查看授权
            </Button>
          )}
          {records && (
            <button
              type="button"
              className="relative z-10 inline-flex min-h-8 shrink-0 items-center gap-1 rounded-md bg-accent-soft px-2 font-medium text-accent hover:bg-accent/10 aria-pressed:bg-accent/10 pointer-coarse:min-h-11"
              aria-label={"查看直播记录 · " + accountLabel}
              aria-pressed={records.selected(m)}
              onClick={() => records.choose(m, filterName)}
            >
              <ListFilter aria-hidden className="size-3.5" />
              查看直播记录
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export type MonitorFilter = "all" | Monitor["state"];

export function LiveMonitors({
  query,
  source,
  overview = false,
  filter,
  setFilter,
  records,
  collapsed = false,
  toggle,
}: {
  records?: RecordFilter;
  source?: string | null;
  collapsed?: boolean;
  toggle?: () => void;
  query: ReturnType<typeof useLiveMonitors>;
  overview?: boolean;
  filter: MonitorFilter;
  setFilter: (value: MonitorFilter) => void;
}) {
  const panel = useRef<HTMLElement>(null);
  const sourceKey = useLocation().key;
  const rows = query.data ?? [];
  const live = rows.filter((m) => m.state === "LIVE").length;
  const unknown = rows.filter((m) => m.state === "UNKNOWN").length;
  useEffect(() => {
    if (!source) return;
    panel.current?.focus({ preventScroll: true });
    panel.current?.scrollIntoView({ block: "start" });
  }, [source, sourceKey]);
  const directory = useInfiniteQuery({
    queryKey: [...root, "list"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listCreators(pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
    enabled: rows.some((m) => m.platform_nickname === undefined),
    retry: false,
  });
  const accounts = new Map(
    directory.data?.pages.flatMap((page) => page.accounts ?? []).map((a) => [a.id, a]),
  );
  const missing = rows.some(
    (m) => m.platform_nickname === undefined && !accounts.has(m.account_id),
  );
  const { fetchNextPage, hasNextPage, isFetching, isError } = directory;
  useEffect(() => {
    if (missing && hasNextPage && !isFetching && !isError) void fetchNextPage();
  }, [missing, hasNextPage, isFetching, isError, fetchNextPage]);
  const sorted = rows
    .filter((m) => filter === "all" || m.state === filter)
    .sort(
      (a, b) =>
        Number(b.account_id === source) - Number(a.account_id === source) ||
        rank[a.state] - rank[b.state],
    );
  const pagination = usePagination(
    sorted,
    "live.monitors.page",
    source ? "source:" + source + ":" + sourceKey : filter,
    overview ? 5 : 6,
  );
  useLayoutEffect(() => {
    if (panel.current) panel.current.scrollTop = 0;
  }, [filter, pagination.controls.page, source]);
  return (
    <section
      ref={panel}
      tabIndex={-1}
      className="@container surface-panel relative min-w-0"
      aria-label="直播监控"
    >
      <RefreshLine active={!collapsed && query.isRefetching} />
      <PanelHeader
        icon={Radio}
        title="直播监控"
        link={overview ? { to: "/live", label: "直播中心" } : undefined}
        collapsed={collapsed}
        summary={
          <div className="flex items-center gap-2">
            {query.isSuccess && (
              <span className="text-xs text-secondary">
                {rows.length} 个账号
                {(live > 0 || !unknown) && ` · ${live} 个直播中`}
                {unknown > 0 && ` · ${unknown} 个待确认`}
              </span>
            )}
            {toggle && (
              <Button
                className="-my-1.5 -mr-2"
                size="iconCompact"
                variant="ghost"
                aria-expanded={!collapsed}
                aria-label={collapsed ? "展开直播监控" : "收起直播监控"}
                onClick={toggle}
              >
                <ChevronDown aria-hidden className={cn(!collapsed && "rotate-180")} />
              </Button>
            )}
          </div>
        }
        filterLabel="筛选监控账号"
        options={
          [
            ["all", "全部"],
            ["LIVE", "直播中"],
            ["OFFLINE", "未开播"],
            ["UNKNOWN", "状态未知"],
          ] as const
        }
        value={filter}
        onChange={setFilter}
      />
      {!collapsed && query.isPending && (
        <RowSkeletons
          label="正在读取直播监控"
          className={overview ? "mt-1" : "mt-3 border-t border-border [&>div]:min-h-20"}
        />
      )}
      {!collapsed &&
        query.isSuccess &&
        source &&
        source !== "all" &&
        !rows.some((m) => m.account_id === source) && (
          <p role="status" className="px-4 py-3 text-xs text-secondary">
            指定账号已不在当前监控范围内。
          </p>
        )}
      {!collapsed && query.isError && (
        <div className="p-4">
          <ReadFailure
            name="直播监控"
            stale={query.isRefetchError}
            message={query.data ? "刷新失败，以下为上次监控结果" : "暂时无法读取直播监控"}
            retrying={query.isFetching}
            retry={() => void query.refetch()}
          />
        </div>
      )}
      {collapsed || !query.data ? null : !rows.length ? (
        <p className="p-5 text-sm text-secondary">
          尚未开启直播监控，前往{" "}
          <Link className="text-accent hover:underline" to="/creators">
            博主管理
          </Link>{" "}
          选择直播平台。
        </p>
      ) : (
        <>
          <div
            className={cn(
              "mt-1 grid isolate",
              !overview &&
                "mt-3 border-t border-border @[640px]:grid-cols-2 [&>div+div]:border-t [&>div]:border-border @[640px]:[&>div:nth-child(2)]:border-t-0 @[640px]:[&>div:nth-child(even)]:border-l",
            )}
          >
            {pagination.items.map((m) => {
              const account = accounts.get(m.account_id);
              return (
                <MonitorRow
                  key={m.account_id}
                  monitor={m}
                  records={records}
                  nickname={
                    m.platform_nickname !== undefined
                      ? m.platform_nickname
                      : account?.creator_id === m.creator_id && account.platform === m.platform
                        ? (account.platform_nickname ?? null)
                        : null
                  }
                />
              );
            })}
          </div>
          {!sorted.length && (
            <EmptyState
              compact
              title={
                filter === "LIVE"
                  ? "暂无确认开播的账号"
                  : filter === "OFFLINE"
                    ? "暂无未开播的账号"
                    : "暂无状态未知的账号"
              }
              action={
                <Button
                  size="compact"
                  onClick={() => {
                    setFilter("all");
                    panel.current?.focus({ preventScroll: true });
                  }}
                >
                  显示全部账号
                </Button>
              }
            />
          )}
          <Pagination sticky {...pagination.controls} />
        </>
      )}
    </section>
  );
}
const rank = { LIVE: 0, UNKNOWN: 1, OFFLINE: 2 };
