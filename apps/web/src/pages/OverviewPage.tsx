import { OverviewResume } from "./OverviewResume";
import { allOverviewLive, overviewRange } from "./live/overviewRange";
import { Pagination } from "../components/Pagination";
import { usePagination } from "../lib/usePagination";
import { useLivePagination } from "./live/useLivePagination";
import { useRef } from "react";
import { ArrowDown, History, Radio, Wallet } from "lucide-react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useLiveMonitors } from "./useLiveMonitors";
import { liveSessionPageRows, useActiveLiveSessions, useLiveSessions } from "./useLiveSessions";
import { PageHeader } from "../components/PageHeader";
import { PanelHeader, PanelTitle } from "../components/PanelHeader";
import { EmptyState } from "../components/states";
import { Button } from "../components/ui/button";
import { DateRangePicker } from "../components/ui/date-range-picker";
import { RowSkeletons } from "../components/Loading";
import { ReadFailure } from "../components/ReadFailure";
import { RefreshLine, Skeleton } from "../components/ui/skeleton";
import { SessionColumns, SessionRecordRow, LiveMonitorRecordRow } from "./live/SessionInfo";
import { liveSourceName } from "./live/sessionTitle";
import { platform } from "./creatorConfig";
import { formatBeijingTime } from "../lib/utils";
import { UsageTotals } from "../components/UsageTotals";
import type { ApiSchemas } from "../api/client";
import { useTabState } from "../stores/tabState";
import { externalServicesQueryKey, loadExternalServices } from "../api/externalServices";
import { OverviewTasksPanel } from "./OverviewTasksPanel";

type Session = ApiSchemas["LiveSession"];
type Monitor = ApiSchemas["LiveMonitor"];

function liveSummary(live: Monitor[], active: Map<string, Session>, unknown: number) {
  const names = live.slice(0, 2).map((monitor) => {
    const source = active.get(monitor.account_id) ?? monitor;
    const name = Array.from(liveSourceName(source));
    const shortName = name.length > 12 ? name.slice(0, 12).join("") + "…" : name.join("");
    return `${shortName}（${platform[monitor.platform]}）`;
  });
  const more = live.length > names.length ? `等 ${live.length} 个账号` : "";
  const summary = names.length ? `${names.join("、")}${more}正在直播。` : "暂未确认有账号开播。";
  return unknown ? `${summary}有 ${unknown} 个账号状态待确认。` : summary;
}

function reveal(section: HTMLElement | null) {
  section?.focus({ preventScroll: true });
  section?.scrollIntoView({ block: "start" });
}

function UsageCard() {
  const query = useQuery({
    queryKey: externalServicesQueryKey,
    queryFn: ({ signal }) => loadExternalServices(signal),
    refetchInterval: 10000,
  });
  return (
    <section
      aria-label="用量与费用"
      aria-busy={query.isPending}
      className="surface-panel relative min-w-0"
    >
      <RefreshLine active={query.isRefetching && !query.isPending} />
      <PanelTitle
        icon={Wallet}
        title="用量与费用"
        link={{ to: "/settings/billing", label: "查看明细" }}
      />
      {query.isPending ? (
        <>
          <div className="grid gap-4 px-4 py-4 sm:grid-cols-2" aria-hidden="true">
            {["今日费用", "本月费用"].map((label) => (
              <div key={label}>
                <Skeleton className="h-3 w-20" />
                <Skeleton className="mt-2 h-8 w-28" />
              </div>
            ))}
          </div>
          <p role="status" className="sr-only">
            正在读取用量与费用
          </p>
        </>
      ) : query.data ? (
        <>
          <UsageTotals budget={query.data.budget} />
          {query.isError && (
            <div className="border-t border-border px-4 py-3">
              <ReadFailure
                name="用量与费用"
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
            name="用量与费用"
            message="暂时无法读取用量与费用"
            retrying={query.isFetching}
            retry={() => void query.refetch()}
          />
        </div>
      )}
    </section>
  );
}

export function OverviewPage() {
  const liveSection = useRef<HTMLElement>(null);
  const recentSection = useRef<HTMLElement>(null);
  const monitors = useLiveMonitors();
  const [site, setSite] = useTabState<"all" | Session["platform"]>("overview.site", "all");
  const [fromDate, setFromDate] = useTabState("overview.fromDate", "");
  const [toDate, setToDate] = useTabState("overview.toDate", "");
  const range = overviewRange(site, fromDate, toDate);
  const invalidRange = !range;
  const dateFilterActive = !!fromDate || !!toDate;
  const filtered = site !== "all" || dateFilterActive;
  // 只有监控已确认开播时，才需要额外查询可跳转的场次。近期列表始终独立刷新。
  const liveMonitors = (monitors.data ?? []).filter((monitor) => monitor.state === "LIVE");
  const unknown = monitors.data?.filter((monitor) => monitor.state === "UNKNOWN") ?? [];
  const { active, query: activeSessions } = useActiveLiveSessions(monitors);
  // 接口最多接收 100 个排除项。超过的场次仍在本地按编号去重。
  const featuredIds = [...active.values()].map((session) => session.id).sort();
  const [firstLive] = liveMonitors;
  const onlyLive =
    firstLive && liveMonitors.length === 1 ? active.get(firstLive.account_id) : undefined;
  const sessions = useLiveSessions(
    {
      ...range?.query,
      ...(featuredIds.length ? { exclude_id: featuredIds.slice(0, 100) } : {}),
    },
    { enabled: !!range },
  );
  const pagination = useLivePagination(
    "overview.recent.page",
    JSON.stringify([site, fromDate, toDate]),
    sessions,
    {
      ready: !!range && !monitors.isPending && (!liveMonitors.length || !activeSessions.isFetching),
    },
  );
  const rows = liveSessionPageRows(sessions.data?.pages ?? [], pagination.page);
  const livePagination = usePagination(liveMonitors, "overview.active.page");
  const preview = sessions.isPlaceholderData;
  const groups = new Map<string, Session[]>();
  for (const row of rows) {
    if (featuredIds.includes(row.id) || !range?.matches(row)) continue;
    const date = formatBeijingTime(row.detected_at).slice(0, 10);
    const group = groups.get(date) ?? [];
    group.push(row);
    groups.set(date, group);
  }

  function clearFilters() {
    setSite("all");
    setFromDate("");
    setToDate("");
    reveal(recentSection.current);
  }

  return (
    <div className="@container space-y-5" data-testid="overview-page">
      <PageHeader
        inlineDescription
        description={
          monitors.isPending
            ? "正在检查直播状态…"
            : monitors.isError
              ? "暂时无法确认直播状态，请查看监控问题。"
              : liveSummary(liveMonitors, active, unknown.length)
        }
      >
        {unknown.length > 0 && !monitors.isError && (
          <Button asChild>
            <Link
              to={
                "/live?monitor=" +
                (unknown.length === 1 && unknown[0]
                  ? encodeURIComponent(unknown[0].account_id)
                  : "all")
              }
            >
              检查监控
            </Link>
          </Button>
        )}
        {onlyLive ? (
          <Button asChild variant="primary">
            <Link to={"/live/" + onlyLive.id}>
              <Radio aria-hidden />
              进入直播
            </Link>
          </Button>
        ) : liveMonitors.length > 0 || monitors.isError ? (
          <Button variant="primary" onClick={() => reveal(liveSection.current)}>
            <ArrowDown aria-hidden />
            {monitors.isError ? "查看监控问题" : "查看正在直播"}
          </Button>
        ) : (
          <Button onClick={() => reveal(recentSection.current)}>
            <ArrowDown aria-hidden />
            查看近期直播
          </Button>
        )}
      </PageHeader>

      {(liveMonitors.length > 0 || monitors.isPending || monitors.isError) && (
        <section
          ref={liveSection}
          tabIndex={-1}
          aria-label="正在直播"
          className="@container surface-panel relative min-w-0 scroll-mt-4"
        >
          <RefreshLine active={monitors.isRefetching || activeSessions.isRefetching} />
          <PanelTitle
            icon={Radio}
            title="正在直播"
            link={{ to: "/live?monitor=all", label: "查看全部" }}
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
          {liveMonitors.length > 0 && activeSessions.isError && (
            <div className="p-4">
              <ReadFailure
                name="在播场次"
                stale={activeSessions.isRefetchError}
                message="暂时无法读取场次详情，仍可查看直播监控。"
                retry={() => void activeSessions.refetch()}
                retrying={activeSessions.isFetching}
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
                const session = active.get(monitor.account_id);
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

      <OverviewTasksPanel />
      <OverviewResume />
      <section
        ref={recentSection}
        tabIndex={-1}
        aria-label="近期直播"
        className="@container surface-panel relative min-w-0 scroll-mt-4"
      >
        <RefreshLine active={sessions.isRefetching} />
        <PanelHeader
          icon={History}
          title="近期直播"
          summary={
            range?.limited && (
              <Link
                to={allOverviewLive}
                className="inline-flex items-center text-xs text-accent hover:underline pointer-coarse:min-h-11"
              >
                全部直播
              </Link>
            )
          }
          link={
            range?.limited
              ? { to: range.href, label: "查看更多" }
              : { to: allOverviewLive, label: "全部直播" }
          }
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
            平台或日期范围无效。
            <Button variant="ghost" size="compact" onClick={clearFilters}>
              清除筛选
            </Button>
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
        {invalidRange ? null : sessions.isPending ? (
          <div className="mt-3 divide-y divide-border border-t border-border">
            <SessionColumns />
            <RowSkeletons label="正在读取直播记录" rows={4} layout="live" />
          </div>
        ) : (
          sessions.data &&
          groups.size === 0 && (
            <EmptyState
              title={
                filtered
                  ? "本页记录中没有匹配的直播"
                  : featuredIds.length
                    ? "暂无其他直播记录"
                    : "暂无直播记录"
              }
              description={
                filtered
                  ? "请调整平台或日期范围。"
                  : featuredIds.length
                    ? "开播场次已在正在直播中展示。"
                    : "为博主开启直播监控后，新发现的场次会显示在这里。"
              }
              action={
                filtered ? (
                  <Button size="compact" onClick={clearFilters}>
                    清除筛选
                  </Button>
                ) : !featuredIds.length ? (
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
        {!invalidRange && !preview && pagination.hint && (
          <p role="status" className="px-4 py-2 text-xs text-secondary">
            {pagination.hint}
          </p>
        )}
        {!invalidRange && !preview && <Pagination sticky {...pagination.controls} />}
      </section>
      <UsageCard />
    </div>
  );
}
