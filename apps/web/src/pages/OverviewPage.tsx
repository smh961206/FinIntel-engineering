import { LiveMonitors, type MonitorFilter } from "./LiveMonitors";
import { useLiveMonitors } from "./useLiveMonitors";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  CircleAlert,
  ChevronRight,
  Clock3,
  ListChecks,
  Radio,
  CircleHelp,
  type LucideIcon,
} from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { TaskIcon } from "./TaskRow";
import { taskTitle } from "./taskPresentation";
import { PanelHeader } from "../components/PanelHeader";
import { PageHeader } from "../components/PageHeader";
import { isProblemError } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { getHealth, getSnapshot, runtimeMode } from "../api/session";
import { listTasks, type Task } from "../api/tasks";
import { RowSkeletons } from "../components/Loading";
import { RefreshLine, Skeleton } from "../components/ui/skeleton";
import { ErrorState, RefreshWarning } from "../components/states";
import { TaskStatusBadge } from "../components/taskStatus";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";

import { cn, formatBeijingClock, formatBeijingTime } from "../lib/utils";

export function OverviewPage() {
  const monitors = useLiveMonitors();
  const [monitorFilter, setMonitorFilter] = useState<MonitorFilter>("all");
  const healthQuery = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
  });
  const snapshotQuery = useQuery({
    queryKey: queryKeys.snapshot,
    queryFn: ({ signal }) => getSnapshot(signal),
  });
  const tasksQuery = useQuery({
    queryKey: [...queryKeys.tasks, "overview"],
    queryFn: ({ signal }) => listTasks({ limit: 100, signal }),
  });

  const health = healthQuery.data;
  const snapshot = snapshotQuery.data;
  const tasks = tasksQuery.data?.items
    .slice()
    .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
  const failed = tasks?.filter((t) => t.state === "FAILED" || t.state === "PARTIAL_SUCCESS");
  const [filter, setFilter] = useState<"recent" | "active" | "failed">("recent");
  const source = filter === "active" ? snapshotQuery : tasksQuery;

  return (
    <div className="@container space-y-5" data-testid="overview-page">
      <PageHeader
        description="查看直播监控、任务进度和近期异常"
        badge={
          health && runtimeMode(health) === "fake" ? (
            <Badge className="border-warning/35 text-warning">Fake 环境</Badge>
          ) : null
        }
      />
      <section aria-label="关键指标" className="grid grid-cols-2 gap-3 @3xl:grid-cols-4">
        <Metric
          icon={Radio}
          label="正在直播"
          loading={monitors.isPending}
          value={monitors.isSuccess ? monitors.data.filter((m) => m.state === "LIVE").length : "—"}
          tone="success"
          selected={monitorFilter === "LIVE"}
          onClick={() => setMonitorFilter(monitorFilter === "LIVE" ? "all" : "LIVE")}
        />
        <Metric
          icon={CircleHelp}
          label="状态未知"
          loading={monitors.isPending}
          value={
            monitors.isSuccess ? monitors.data.filter((m) => m.state === "UNKNOWN").length : "—"
          }
          tone={monitors.data?.some((m) => m.state === "UNKNOWN") ? "warning" : "neutral"}
          selected={monitorFilter === "UNKNOWN"}
          onClick={() => setMonitorFilter(monitorFilter === "UNKNOWN" ? "all" : "UNKNOWN")}
        />
        <Metric
          icon={Activity}
          label="活动任务"
          loading={snapshotQuery.isPending}
          value={snapshotQuery.isSuccess ? snapshotQuery.data.active_tasks.length : "—"}
          selected={filter === "active"}
          onClick={() => setFilter(filter === "active" ? "recent" : "active")}
        />
        <Metric
          icon={CircleAlert}
          label="近期异常"
          loading={tasksQuery.isPending}
          value={tasksQuery.isSuccess ? (failed?.length ?? "—") : "—"}
          tone={failed?.length ? "warning" : "neutral"}
          selected={filter === "failed"}
          onClick={() => setFilter(filter === "failed" ? "recent" : "failed")}
        />
      </section>
      <div className="grid items-start gap-4 @4xl:grid-cols-[minmax(0,1fr)_minmax(0,1.28fr)]">
        <LiveMonitors
          overview
          query={monitors}
          filter={monitorFilter}
          setFilter={setMonitorFilter}
        />
        <section aria-label="任务动态" className="surface-panel relative min-w-0 overflow-hidden">
          <RefreshLine active={source.isRefetching} />
          <PanelHeader
            icon={ListChecks}
            title="任务动态"
            link={{ to: "/tasks", label: "任务中心" }}
            filterLabel="筛选任务"
            options={
              [
                ["recent", "最近"],
                ["active", "活动"],
                ["failed", "异常"],
              ] as const
            }
            value={filter}
            onChange={setFilter}
          />
          {source.isError && !source.data ? (
            <ErrorState
              description={
                isProblemError(source.error)
                  ? source.error.problem.title
                  : "暂时无法读取任务，请重试。"
              }
              onRetry={() => void source.refetch()}
              retrying={source.isFetching}
            />
          ) : !source.data ? (
            <RowSkeletons label="正在读取任务" rows={4} />
          ) : (
            <>
              <RefreshWarning query={source} label="任务" />
              <TaskList
                key={filter}
                items={
                  filter === "recent"
                    ? (tasks ?? [])
                    : filter === "active"
                      ? (snapshot?.active_tasks ?? [])
                      : (failed ?? [])
                }
                empty={
                  {
                    recent: "暂无任务记录",
                    active: "当前没有活动任务",
                    failed: "近期没有异常任务",
                  }[filter]
                }
              />
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-3 text-xs text-muted">
                <span>
                  {filter === "active"
                    ? "当前活动队列"
                    : filter === "failed"
                      ? `最近 ${tasks?.length} 项中的失败及部分完成任务`
                      : `最近 ${tasks?.length} 项任务 · 按更新时间排序`}
                </span>
                <span className="flex items-center gap-1">
                  <Clock3 aria-hidden className="size-3.5" />
                  {formatBeijingClock(new Date(source.dataUpdatedAt))} 更新
                </span>
              </div>
            </>
          )}
        </section>
      </div>
    </div>
  );
}

function Metric({
  icon: Icon,
  label,
  value,
  loading,
  tone = "accent",
  selected,
  onClick,
}: {
  icon: LucideIcon;
  label: string;
  value: string | number;
  loading: boolean;
  tone?: "success" | "warning" | "neutral" | "accent";
  selected: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onClick}
      className={cn(
        "surface-panel group flex min-w-0 items-center justify-between gap-1 p-3 text-left @lg:p-4",
        "cursor-pointer hover:border-accent/50 hover:bg-accent/5 aria-pressed:border-accent/60 aria-pressed:bg-accent-soft",
      )}
    >
      <span className="grid gap-1">
        <span className="flex items-center gap-1 text-xs text-secondary">
          {label}
          <ChevronRight className="size-3 text-muted group-hover:text-accent" aria-hidden />
        </span>
        <span
          aria-busy={loading}
          className="flex h-7 items-center text-lg font-semibold tabular-nums @lg:h-8 @lg:text-2xl"
        >
          {loading ? <Skeleton className="h-5 w-9" /> : value}
        </span>
      </span>
      <span
        className={cn(
          "grid size-7 shrink-0 place-items-center rounded-lg @lg:size-10",
          {
            accent: "bg-accent-soft text-accent",
            success: "bg-success/10 text-success",
            warning: "bg-warning/10 text-warning",
            neutral: "bg-surface-muted text-secondary",
          }[tone],
        )}
      >
        <Icon className="size-4 @lg:size-5" aria-hidden />
      </span>
    </button>
  );
}

function TaskList({ items, empty }: { items: Task[]; empty: string }) {
  const [limit, setLimit] = useState(7);
  if (!items.length)
    return (
      <div role="status" className="grid justify-items-center gap-3 py-12 text-sm text-secondary">
        <ListChecks className="size-7 text-muted" aria-hidden />
        {empty}
      </div>
    );
  return (
    <>
      <ul className="@container divide-y divide-border">
        {items.slice(0, limit).map((task) => {
          const time = formatBeijingTime(task.updated_at);
          const running = task.state === "RUNNING";
          const percent = task.progress === null ? null : Math.round(task.progress * 100);
          return (
            <li key={task.id}>
              <Link
                to={"/tasks/" + task.id}
                className="group flex flex-wrap items-center gap-2 px-3 py-3 transition-colors hover:bg-surface-muted focus-visible:outline-offset-[-2px] @sm:px-4"
              >
                <TaskIcon kind={task.kind} />
                <span className="grid min-w-0 flex-1 gap-1 @sm:ml-1">
                  <span
                    title={task.kind}
                    className="truncate text-sm font-medium group-hover:text-accent"
                  >
                    {taskTitle(task.kind)}
                  </span>
                  <span className="flex flex-wrap gap-x-2 text-xs text-muted">
                    <span title={task.id} className="font-mono">
                      #{task.id.slice(0, 8)}
                    </span>
                    <time dateTime={task.updated_at} className="tabular-nums">
                      {time}
                    </time>
                    {task.attempt_no > 1 && <span>第 {task.attempt_no} 次尝试</span>}
                  </span>
                </span>
                {running ? (
                  <span className="order-last flex w-full items-center gap-2 pl-11 text-xs tabular-nums text-secondary @lg:order-none @lg:w-28 @lg:pl-0">
                    <span
                      role="progressbar"
                      aria-label="任务进度"
                      aria-valuenow={percent ?? undefined}
                      className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-muted"
                    >
                      {percent === null ? (
                        <span className="fi-track h-full" />
                      ) : (
                        <span
                          className="block h-full rounded-full bg-accent"
                          style={{ width: `${percent}%` }}
                        />
                      )}
                    </span>
                    {percent === null ? "进度未知" : `${percent}%`}
                  </span>
                ) : task.state !== "SUCCESS" && percent !== null ? (
                  <span className="text-xs tabular-nums text-secondary">{percent}%</span>
                ) : null}
                <TaskStatusBadge state={task.state} />
                <ChevronRight
                  aria-hidden
                  className="size-4 shrink-0 text-muted group-hover:text-accent"
                />
              </Link>
            </li>
          );
        })}
      </ul>
      {items.length > limit && (
        <Button
          className="w-full"
          size="compact"
          variant="ghost"
          onClick={() => setLimit(limit + 10)}
        >
          显示更多（剩余 {items.length - limit} 项）
        </Button>
      )}
    </>
  );
}
