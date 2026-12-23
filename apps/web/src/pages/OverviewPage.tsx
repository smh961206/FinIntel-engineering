import { Pagination } from "../components/Pagination";
import { useCursorPagination, usePagination } from "../lib/usePagination";
import { useMemo } from "react";
import { History, Radio, Wallet } from "lucide-react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useLiveMonitors } from "./useLiveMonitors";
import { liveSessionPageRows, liveSessionRows, useLiveSessions } from "./useLiveSessions";
import { PageHeader } from "../components/PageHeader";
import { PanelHeader, PanelTitle } from "../components/PanelHeader";
import { EmptyState } from "../components/states";
import { DateRangePicker } from "../components/ui/date-range-picker";
import { RowSkeletons } from "../components/Loading";
import { ReadFailure } from "../components/ReadFailure";
import { RefreshLine, Skeleton } from "../components/ui/skeleton";
import { SessionColumns, SessionRecordRow, LiveMonitorRecordRow } from "./live/SessionInfo";
import { platform } from "./creatorConfig";
import { formatBeijingTime, formatMoney } from "../lib/utils";
import type { ApiSchemas } from "../api/client";
import { useTabState } from "../stores/tabState";
import { externalServicesQueryKey, loadExternalServices } from "../api/externalServices";
import { OverviewTasksPanel } from "./OverviewTasksPanel";

type Session = ApiSchemas["LiveSession"];

function sourceKey(row: Pick<Session, "creator_id" | "platform">) {
  return row.creator_id + "/" + row.platform;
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

function UsageCard() {
  const query = useQuery({
    queryKey: externalServicesQueryKey,
    queryFn: ({ signal }) => loadExternalServices(signal),
    refetchInterval: 10000,
  });
  return (
    <section
      aria-label="调用费用"
      aria-busy={query.isPending}
      className="surface-panel relative min-w-0"
    >
      <RefreshLine active={query.isRefetching && !query.isPending} />
      <PanelTitle
        icon={Wallet}
        title="调用费用"
        link={{ to: "/settings/billing", label: "查看明细" }}
      />
      {query.isPending ? (
        <>
          <div className="grid gap-4 px-4 py-4 sm:grid-cols-2" aria-hidden="true">
            {["今日调用费用", "本月调用费用"].map((label) => (
              <div key={label}>
                <Skeleton className="h-3 w-20" />
                <Skeleton className="mt-2 h-8 w-28" />
              </div>
            ))}
          </div>
          <p role="status" className="sr-only">
            正在读取调用费用
          </p>
        </>
      ) : query.data ? (
        <>
          <dl className="grid gap-4 px-4 py-4 sm:grid-cols-2">
            <div className="min-w-0">
              <dt className="text-xs leading-5 text-secondary">今日调用费用</dt>
              <dd className="mt-1 text-2xl font-semibold tabular-nums text-ink">
                {formatMoney(query.data.budget.day_spent, query.data.budget.currency)}
              </dd>
            </div>
            <div className="min-w-0 sm:border-l sm:border-border sm:pl-4">
              <dt className="text-xs leading-5 text-secondary">本月调用费用</dt>
              <dd className="mt-1 text-2xl font-semibold tabular-nums text-ink">
                {formatMoney(query.data.budget.month_spent, query.data.budget.currency)}
              </dd>
            </div>
          </dl>
          <div className="border-t border-border px-4 py-3">
            <p className="text-xs leading-5 text-secondary">
              按北京时间入账金额统计，含估算费用；待对账不计入。
            </p>
          </div>
          {query.isError && (
            <div className="border-t border-border px-4 py-3">
              <ReadFailure
                name="调用费用"
                stale
                retrying={query.isFetching}
                retry={() => void query.refetch()}
              />
            </div>
          )}
        </>
      ) : (
        <div className="p-4">
          <ReadFailure
            name="调用费用"
            message={query.error.message}
            retrying={query.isFetching}
            retry={() => void query.refetch()}
          />
        </div>
      )}
    </section>
  );
}

export function OverviewPage() {
  const monitors = useLiveMonitors();
  const [site, setSite] = useTabState<"all" | Session["platform"]>("overview.site", "all");
  const [fromDate, setFromDate] = useTabState("overview.fromDate", "");
  const [toDate, setToDate] = useTabState("overview.toDate", "");
  const invalidRange = !!fromDate && !!toDate && fromDate > toDate;
  const from = invalidRange ? undefined : startOfDay(fromDate);
  const to = invalidRange ? undefined : endOfDayExclusive(toDate);
  const dateFilterActive = !!fromDate || !!toDate;
  const activeSessions = useLiveSessions({ limit: 100 });
  const activeRows = useMemo(
    () => liveSessionRows(activeSessions.data?.pages ?? []),
    [activeSessions.data],
  );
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
  const featuredIds = liveMonitors
    .flatMap((monitor) => {
      const session = active.get(sourceKey(monitor));
      return session ? [session.id] : [];
    })
    .sort();
  const sessions = useLiveSessions({
    ...(site !== "all" ? { platform: site } : {}),
    ...(featuredIds.length ? { exclude_id: featuredIds } : {}),
    ...(from ? { from } : {}),
    ...(to ? { to } : {}),
  });
  const pagination = useCursorPagination(
    "overview.recent.page",
    JSON.stringify([site, fromDate, toDate]),
    sessions,
  );
  const rows = liveSessionPageRows(sessions.data?.pages ?? [], pagination.page);
  const livePagination = usePagination(liveMonitors, "overview.active.page");
  const preview = sessions.isPlaceholderData;
  const groups = new Map<string, Session[]>();
  for (const row of rows) {
    if (
      (preview || pagination.controls.total == null) &&
      (featuredIds.includes(row.id) || (site !== "all" && row.platform !== site))
    )
      continue;
    const date = formatBeijingTime(row.detected_at).slice(0, 10);
    const group = groups.get(date) ?? [];
    group.push(row);
    groups.set(date, group);
  }

  return (
    <div className="@container space-y-5" data-testid="overview-page">
      <PageHeader description="浏览直播与近期记录" />

      <UsageCard />
      <OverviewTasksPanel />

      {(liveMonitors.length > 0 || monitors.isPending || monitors.isError) && (
        <section aria-label="正在直播" className="@container surface-panel relative min-w-0">
          <RefreshLine active={monitors.isRefetching} />
          <PanelTitle
            icon={Radio}
            title="正在直播"
            link={{ to: "/live", label: "查看全部" }}
            summary={
              liveMonitors.length > 0 && (
                <span className="text-xs tabular-nums text-secondary">
                  {liveMonitors.length} 个直播中
                </span>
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
          {(monitors.isPending || liveMonitors.length > 0) && (
            <div className="divide-y divide-border">
              <SessionColumns />
              {monitors.isPending && (
                <RowSkeletons label="正在读取直播监控" rows={2} layout="live" />
              )}
              {livePagination.items.map((monitor) => {
                const session = active.get(sourceKey(monitor));
                return session ? (
                  <SessionRecordRow key={monitor.account_id} session={session} />
                ) : (
                  <LiveMonitorRecordRow key={monitor.account_id} monitor={monitor} />
                );
              })}
            </div>
          )}
          <Pagination sticky {...livePagination.controls} />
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
            <DateRangePicker
              value={{ from: fromDate, to: toDate }}
              onChange={({ from, to }) => {
                setFromDate(from);
                setToDate(to);
              }}
            />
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
                site !== "all" || dateFilterActive
                  ? "本页记录中没有匹配的直播"
                  : featuredIds.length
                    ? "暂无其他直播记录"
                    : "暂无直播记录"
              }
              description={
                site !== "all" || dateFilterActive
                  ? "请调整平台或日期范围。"
                  : featuredIds.length
                    ? "开播场次已在正在直播中展示。"
                    : "发现直播并创建会话后，会在这里显示。"
              }
              action={
                site === "all" && !dateFilterActive && !featuredIds.length ? (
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
        {!preview && <Pagination sticky {...pagination.controls} />}
      </section>
    </div>
  );
}
