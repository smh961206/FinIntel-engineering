import { ReadFailure } from "./live/ReadFailure";
import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useId, useState } from "react";
import { RowSkeletons } from "../components/Loading";
import { RefreshLine } from "../components/ui/skeleton";
import { PanelHeader } from "../components/PanelHeader";
import { ChevronDown, Clock3, CircleAlert, ListFilter, Radio } from "lucide-react";
import { listCreators } from "../api/creators";
import { platform, root } from "./creatorConfig";
import { Avatar, PlatformBadge } from "./creatorUi";
import { Button } from "../components/ui/button";
import type { useLiveMonitors } from "./useLiveMonitors";
import { Link } from "react-router-dom";
import type { ApiSchemas } from "../api/client";
import { formatBeijingTime, cn } from "../lib/utils";

type Monitor = ApiSchemas["LiveMonitor"];
const reasons: Record<NonNullable<Monitor["reason"]>, string> = {
  PENDING: "等待首次检测",
  STALE: "检测结果已过期",
  AUTH: "请检查平台授权",
  BINDING: "请核验直播间",
  LIMITED: "平台限频",
  VERIFY: "验证未完成，请检查授权后重新开启监控",
  ERROR: "检测失败，稍后重试",
  PAUSED: "检测已暂停，请检查连接后重新开启监控",
};
const labels = { LIVE: "直播中", OFFLINE: "未开播", UNKNOWN: "状态未知" };

function MonitorStatus({ monitor: m }: { monitor: Monitor }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const badge = (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium",
        m.state === "LIVE"
          ? "bg-success/10 text-success"
          : m.state === "UNKNOWN"
            ? "bg-warning/10 text-warning"
            : "bg-surface-muted text-secondary",
      )}
    >
      {m.reason ? (
        <CircleAlert className="size-3.5" aria-hidden />
      ) : (
        <span className="size-1.5 rounded-full bg-current" />
      )}
      {labels[m.state]}
    </span>
  );
  if (!m.reason) return badge;
  const retry = m.next_poll_at && ["LIMITED", "ERROR"].includes(m.reason);
  return (
    <div
      className={cn("relative", open ? "z-20" : "z-10")}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        className="flex cursor-help rounded-full"
        aria-describedby={id}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "Escape") setOpen(false);
        }}
      >
        {badge}
      </button>
      <div
        id={id}
        role="tooltip"
        hidden={!open}
        className="absolute right-0 top-full mt-1 w-max max-w-[min(14rem,65vw)] rounded-lg border border-border bg-surface px-3 py-2 text-xs leading-5 text-ink shadow-lg"
      >
        {reasons[m.reason]}
        {retry && m.next_poll_at && " · " + formatBeijingTime(m.next_poll_at) + " 后重试"}
      </div>
    </div>
  );
}

interface RecordFilter {
  selected: (monitor: Monitor) => boolean;
  choose: (monitor: Monitor) => void;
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
  const name = nickname || m.name;
  return (
    <div
      className={cn(
        "group relative flex min-w-0 items-center gap-2 bg-surface px-3 @[340px]:gap-3 @[340px]:px-4 py-3 transition-colors hover:bg-surface-muted/60 focus-within:bg-surface-muted/60",
        records?.selected(m) && "bg-accent-soft hover:bg-accent-soft focus-within:bg-accent-soft",
        !records && "rounded-lg",
      )}
    >
      <Avatar
        creator={{ id: m.creator_id, active: true, name }}
        accounts={[{ id: m.account_id, creator_id: m.creator_id, platform: m.platform }]}
      />
      <div className="min-w-0 flex-1">
        <div className="flex items-center justify-between gap-1.5">
          <Link
            to={"/creators/" + m.creator_id + "#account-" + m.account_id}
            title={name}
            className="flex min-w-0 items-center gap-1.5 text-sm after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-inset focus-visible:after:ring-accent"
          >
            <span className="truncate font-semibold group-hover:text-accent">{name}</span>
            <span className="relative z-10 inline-flex shrink-0 [&_svg]:size-4">
              <PlatformBadge kind={m.platform} />
            </span>
          </Link>
          <div className="shrink-0">
            <MonitorStatus monitor={m} />
          </div>
        </div>
        <div className="mt-1 flex items-center justify-between gap-1 text-xs tabular-nums text-muted">
          <span>
            <span className={cn(records && "sr-only")}>最近检测 </span>
            {records && <Clock3 aria-hidden className="mr-1 inline size-3.5 align-text-bottom" />}
            {m.checked_at ? (
              <time dateTime={m.checked_at} title={"最近检测 " + formatBeijingTime(m.checked_at)}>
                {formatBeijingTime(m.checked_at)}
              </time>
            ) : (
              "暂无记录"
            )}
          </span>
          {records && (
            <button
              type="button"
              className="relative z-10 inline-flex min-h-7 shrink-0 items-center gap-1 rounded px-1 font-medium text-accent hover:bg-accent/10 aria-pressed:bg-accent/10"
              aria-label={`筛选${name}的${platform[m.platform]}直播记录`}
              aria-pressed={records.selected(m)}
              onClick={() => records.choose(m)}
            >
              <ListFilter aria-hidden className="size-3.5" />
              场次
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export type MonitorFilter = "all" | "LIVE" | "UNKNOWN";

export function LiveMonitors({
  query,
  overview = false,
  filter,
  setFilter,
  records,
  collapsed = false,
  toggle,
}: {
  records?: RecordFilter;
  collapsed?: boolean;
  toggle?: () => void;
  query: ReturnType<typeof useLiveMonitors>;
  overview?: boolean;
  filter: MonitorFilter;
  setFilter: (value: MonitorFilter) => void;
}) {
  const rows = query.data ?? [];
  const directory = useInfiniteQuery({
    queryKey: [...root, "list"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listCreators(pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
    enabled: rows.length > 0,
    retry: false,
  });
  const accounts = new Map(
    directory.data?.pages.flatMap((page) => page.accounts ?? []).map((a) => [a.id, a]),
  );
  const missing = rows.some((m) => !accounts.has(m.account_id));
  const { fetchNextPage, hasNextPage, isFetching, isError } = directory;
  useEffect(() => {
    if (missing && hasNextPage && !isFetching && !isError) void fetchNextPage();
  }, [missing, hasNextPage, isFetching, isError, fetchNextPage]);
  const sorted = rows
    .filter((m) => filter === "all" || m.state === filter)
    .sort((a, b) => rank[a.state] - rank[b.state]);
  const [expanded, setExpanded] = useState(false);
  const limit = overview ? 5 : 6;
  return (
    <section className="@container surface-panel relative min-w-0" aria-label="直播监控">
      <RefreshLine active={!collapsed && query.isRefetching} />
      <PanelHeader
        icon={Radio}
        title="直播监控"
        link={overview ? { to: "/live", label: "实时直播" } : undefined}
        collapsed={collapsed}
        summary={
          <div className="flex items-center gap-2">
            {query.isSuccess && (
              <span className="text-xs text-secondary">
                {rows.length} 个账号 · {rows.filter((m) => m.state === "LIVE").length} 个直播中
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
            ["UNKNOWN", "状态未知"],
          ] as const
        }
        value={filter}
        onChange={(key) => {
          setFilter(key);
          setExpanded(false);
        }}
      />
      {!collapsed && query.isPending && (
        <RowSkeletons
          label="正在读取直播监控"
          className={overview ? "mt-1" : "mt-3 border-t border-border [&>div]:min-h-20"}
        />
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
              "mt-1 grid",
              !overview &&
                "mt-3 border-t border-border @[640px]:grid-cols-2 [&>div+div]:border-t [&>div]:border-border @[640px]:[&>div:nth-child(2)]:border-t-0 @[640px]:[&>div:nth-child(even)]:border-l",
            )}
          >
            {sorted.slice(0, expanded ? undefined : limit).map((m) => {
              const account = accounts.get(m.account_id);
              return (
                <MonitorRow
                  key={m.account_id}
                  monitor={m}
                  records={records}
                  nickname={
                    account?.creator_id === m.creator_id && account.platform === m.platform
                      ? (account.platform_nickname ?? null)
                      : null
                  }
                />
              );
            })}
          </div>
          {!sorted.length && (
            <p role="status" className="p-6 text-center text-sm text-secondary">
              {filter === "LIVE" ? "暂无确认开播的账号" : "暂无状态未知的账号"}
            </p>
          )}
          {sorted.length > limit && (
            <Button
              className="w-full"
              size="compact"
              variant="ghost"
              aria-expanded={expanded}
              onClick={() => setExpanded(!expanded)}
            >
              {expanded ? "收起" : "查看全部 " + String(sorted.length) + " 个账号"}
            </Button>
          )}
        </>
      )}
    </section>
  );
}
const rank = { LIVE: 0, UNKNOWN: 1, OFFLINE: 2 };
