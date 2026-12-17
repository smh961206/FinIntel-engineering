import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  CircleAlert,
  ChevronRight,
  Clock3,
  ListChecks,
  RefreshCw,
  Radio,
  Server,
  Sparkles,
  WalletCards,
  Wifi,
  type LucideIcon,
} from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { TaskIcon } from "./TaskRow";
import { taskTitle } from "./taskPresentation";
import { PageHeader } from "../components/PageHeader";
import { isProblemError } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { getHealth, getSnapshot, runtimeMode, type Health } from "../api/session";
import { listTasks, type Task } from "../api/tasks";
import { ErrorState, LoadingState } from "../components/states";
import { TaskStatusBadge } from "../components/taskStatus";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { useSseCoordinator } from "../sse/SseCoordinator";

import { cn, formatBeijingClock, formatBeijingTime } from "../lib/utils";
import { sseLabels } from "../sse/labels";

export function OverviewPage() {
  const sse = useSseCoordinator();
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

  const queries = [healthQuery, snapshotQuery, tasksQuery];
  const busy = queries.some((q) => q.isFetching);
  const refresh = () => {
    for (const q of queries) void q.refetch();
  };
  const health = healthQuery.data;
  const snapshot = snapshotQuery.data;
  const tasks = tasksQuery.data?.items
    .slice()
    .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
  const failed = tasks?.filter((t) => t.state === "FAILED" || t.state === "PARTIAL_SUCCESS");
  const error = healthQuery.error ?? snapshotQuery.error ?? tasksQuery.error;
  const [filter, setFilter] = useState<"recent" | "active" | "failed">("recent");
  const source = filter === "active" ? snapshotQuery : tasksQuery;
  const connected = sse.status === "connected";

  return (
    <div className="@container space-y-5" data-testid="overview-page">
      <PageHeader
        description="查看本地服务状态、任务进度和近期异常"
        badge={
          health && runtimeMode(health) === "fake" ? (
            <Badge className="border-warning/35 text-warning">Fake 环境</Badge>
          ) : null
        }
      >
        <Button
          aria-label="刷新总览"
          title="刷新总览"
          size="icon"
          disabled={busy}
          onClick={refresh}
        >
          <RefreshCw aria-hidden className={cn(busy && "animate-spin")} />
        </Button>
        <Button asChild variant="primary">
          <Link to="/tasks">
            打开任务中心
            <ArrowRight aria-hidden />
          </Link>
        </Button>
      </PageHeader>
      {error ? (
        <ErrorState
          description={
            isProblemError(error)
              ? error.problem.title + "（" + error.problem.code + "）"
              : "总览数据暂不可用，请检查本地服务。"
          }
          onRetry={refresh}
        />
      ) : !health || !snapshot || !tasks || !failed ? (
        <LoadingState label="正在加载系统运行状态与任务统计" />
      ) : (
        <>
          <section aria-label="关键指标" className="grid grid-cols-2 gap-3 @3xl:grid-cols-4">
            <Metric
              icon={Server}
              label="系统状态"
              value={{ ok: "正常", degraded: "部分异常", unavailable: "不可用" }[health.status]}
              tone={health.status === "ok" ? "success" : "warning"}
            />
            <Metric
              icon={Wifi}
              label="实时连接"
              value={connected ? "已连接" : sseLabels[sse.status]}
              tone={connected ? "success" : "warning"}
            />
            <Metric
              icon={Activity}
              label="活动任务"
              value={snapshot.active_tasks.length}
              onClick={() => setFilter("active")}
            />
            <Metric
              icon={CircleAlert}
              label="近期异常"
              value={failed.length}
              tone={failed.length ? "warning" : "neutral"}
              onClick={() => setFilter("failed")}
            />
          </section>
          <div className="grid items-start gap-4 @4xl:grid-cols-[minmax(0,1fr)_minmax(280px,32%)]">
            <section aria-label="任务动态" className="surface-panel min-w-0">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border p-4">
                <h2 className="flex items-center gap-2 font-semibold">
                  <ListChecks className="size-4 text-accent" aria-hidden />
                  任务动态
                </h2>
                <div
                  role="group"
                  aria-label="筛选任务"
                  className="flex rounded-lg bg-surface-muted p-1"
                >
                  {(
                    [
                      ["recent", "最近"],
                      ["active", "活动"],
                      ["failed", "异常"],
                    ] as const
                  ).map(([key, label]) => (
                    <Button
                      key={key}
                      variant="ghost"
                      size="compact"
                      aria-pressed={filter === key}
                      className="h-7 px-3 aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm"
                      onClick={() => setFilter(key)}
                    >
                      {label}
                    </Button>
                  ))}
                </div>
              </div>
              <TaskList
                key={filter}
                items={
                  filter === "recent" ? tasks : filter === "active" ? snapshot.active_tasks : failed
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
                      ? `最近 ${tasks.length} 项中的失败及部分完成任务`
                      : `最近 ${tasks.length} 项任务 · 按更新时间排序`}
                </span>
                <span className="flex items-center gap-1">
                  <Clock3 aria-hidden className="size-3.5" />
                  {formatBeijingClock(new Date(source.dataUpdatedAt))} 更新
                </span>
              </div>
            </section>
            <div className="grid min-w-0 gap-4 @2xl:grid-cols-2 @4xl:grid-cols-1">
              <Components health={health} />
              <section className="surface-panel space-y-3 p-4">
                <h2 className="font-semibold">模块状态</h2>
                {(
                  [
                    [Radio, "直播与录制", "未接入"],
                    [Sparkles, "知识与情报", "未接入"],
                    [
                      WalletCards,
                      "预算与费用",
                      snapshot.budget.revision === 0 ? "未配置" : "预算已配置",
                    ],
                  ] as const
                ).map(([Icon, label, state]) => (
                  <div key={label} className="flex items-center gap-2 text-sm text-secondary">
                    <Icon className="size-4 text-muted" aria-hidden />
                    {label}
                    <Badge className="ml-auto">{state}</Badge>
                  </div>
                ))}
              </section>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

function Metric({
  icon: Icon,
  label,
  value,
  tone = "accent",
  onClick,
}: {
  icon: LucideIcon;
  label: string;
  value: string | number;
  tone?: "success" | "warning" | "neutral" | "accent";
  onClick?: () => void;
}) {
  const Tag = onClick ? "button" : "div";
  return (
    <Tag
      onClick={onClick}
      className={cn(
        "surface-panel group flex min-w-0 items-center justify-between gap-1 p-3 text-left @lg:p-4",
        onClick && "cursor-pointer hover:border-accent/50 hover:bg-accent/5",
      )}
    >
      <span className="grid gap-1">
        <span className="flex items-center gap-1 text-xs text-secondary">
          {label}
          {onClick && (
            <ChevronRight className="size-3 text-muted group-hover:text-accent" aria-hidden />
          )}
        </span>
        <span className="text-lg font-semibold tabular-nums @lg:text-2xl">{value}</span>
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
    </Tag>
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
                    <time dateTime={task.updated_at} title={time}>
                      {time.slice(5, 16)}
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
                        <span className="block h-full bg-accent/30 motion-safe:animate-pulse" />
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

const componentNames: Record<string, string> = {
  liveness: "服务响应",
  config: "配置检查",
  runtime: "运行模式",
  database: "数据库",
  schema: "数据库版本",
  table_count: "数据表检查",
  business_runtime: "业务服务",
};

function Components({ health }: { health: Health }) {
  return (
    <section className="surface-panel min-w-0 p-4">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h2 className="font-semibold">系统组件</h2>
        <time
          dateTime={health.at}
          title={formatBeijingTime(health.at)}
          className="text-xs text-muted"
        >
          {formatBeijingTime(health.at).slice(-8)} 检查
        </time>
      </div>
      {health.components.map(({ name, status }) => {
        const ok = status === "ok" || status.startsWith("ok:");
        const mode = name === "runtime" ? runtimeMode(health) : null;
        const label = ok
          ? "正常"
          : status.startsWith("ready:")
            ? "就绪"
            : mode === "auth"
              ? "平台授权"
              : mode === "fake"
                ? "模拟环境"
                : "查看详情";
        return (
          <details key={name} className="group border-b border-border last:border-0">
            <summary className="flex cursor-pointer list-none items-center gap-1 py-2.5 text-sm text-secondary hover:text-ink">
              <span className="mr-auto truncate">{componentNames[name] ?? name}</span>
              <span
                className={cn(
                  "shrink-0 text-xs",
                  ok || label === "就绪"
                    ? "text-success"
                    : label === "查看详情"
                      ? "text-warning"
                      : "text-secondary",
                )}
              >
                {label}
              </span>
              <ChevronRight
                className="size-3.5 shrink-0 text-muted group-open:rotate-90"
                aria-hidden
              />
            </summary>
            <p className="mb-2 break-all rounded-md bg-surface-muted p-2 font-mono text-xs text-secondary">
              {name} · {status}
            </p>
          </details>
        );
      })}
      {!health.components.length && <p className="text-sm text-muted">暂无组件信息</p>}
    </section>
  );
}
