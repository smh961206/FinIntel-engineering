import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  CircleAlert,
  Database,
  Radio,
  Server,
  Sparkles,
  WalletCards,
} from "lucide-react";
import { Link } from "react-router-dom";

import { isProblemError } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { getHealth, getSnapshot, runtimeMode } from "../api/session";
import { listTasks } from "../api/tasks";
import { ErrorState, LoadingState } from "../components/states";
import { taskStateLabels, TaskStatusBadge } from "../components/taskStatus";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { useSseCoordinator } from "../sse/SseCoordinator";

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

  if (
    (healthQuery.isPending && healthQuery.isLoading) ||
    (snapshotQuery.isPending && snapshotQuery.isLoading) ||
    (tasksQuery.isPending && tasksQuery.isLoading)
  ) {
    return <LoadingState label="正在加载系统运行状态与任务统计" />;
  }

  const firstError = healthQuery.error ?? snapshotQuery.error ?? tasksQuery.error;
  if (firstError !== null) {
    const description = isProblemError(firstError)
      ? `${firstError.problem.title}（${firstError.problem.code}）`
      : "总览数据不可用，请确认正式 Session 与本地 API 已连接。";
    return (
      <ErrorState
        description={description}
        onRetry={() => {
          void healthQuery.refetch();
          void snapshotQuery.refetch();
          void tasksQuery.refetch();
        }}
      />
    );
  }

  const health = healthQuery.data;
  const snapshot = snapshotQuery.data;
  const tasks = tasksQuery.data?.items ?? [];
  const failed = tasks.filter(
    (task) => task.state === "FAILED" || task.state === "PARTIAL_SUCCESS",
  ).length;
  const active = tasks.filter(
    (task) => !["SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"].includes(task.state),
  ).length;
  const mode = health === undefined ? null : runtimeMode(health);

  return (
    <div className="space-y-5" data-testid="overview-page">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="mb-1 flex items-center gap-2">
            <Badge>M0-05</Badge>
            {mode === "fake" ? (
              <Badge className="border-warning/35 text-warning">Fake 环境</Badge>
            ) : null}
          </div>
          <h1 className="text-2xl leading-[1.3] font-semibold">总览</h1>
          <p className="mt-1 text-sm text-secondary">
            仅展示正式 API 已提供的系统状态与任务信息；未接入模块明确不可用。
          </p>
        </div>
        <Button asChild variant="primary">
          <Link to="/tasks">
            打开任务中心
            <ArrowRight aria-hidden="true" />
          </Link>
        </Button>
      </div>

      <section aria-label="关键指标" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <MetricCard
          icon={Server}
          label="系统状态"
          value={health?.status === "ok" ? "正常" : (health?.status ?? "不可用")}
          note={health?.components.find((item) => item.name === "runtime")?.status ?? "未提供"}
        />
        <MetricCard
          icon={Activity}
          label="活动任务"
          value={snapshot === undefined ? "不可用" : String(snapshot.active_tasks.length)}
          note="来自正式 Snapshot"
        />
        <MetricCard
          icon={Sparkles}
          label="实时连接"
          value={sse.status === "connected" ? "已连接" : "恢复中"}
          note={`epoch ${sse.epoch?.slice(0, 8) ?? "未知"}`}
        />
        <MetricCard
          icon={CircleAlert}
          label="近期异常任务"
          value={String(failed)}
          note={`当前加载 ${tasks.length} 项任务`}
        />
      </section>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.6fr)_minmax(300px,0.8fr)]">
        <section className="surface-panel overflow-hidden">
          <div className="flex items-center justify-between border-b border-border px-4 py-3">
            <div>
              <h2 className="font-semibold">活动任务</h2>
              <p className="text-xs text-muted">Snapshot 返回的活动队列，不伪造总量。</p>
            </div>
            <Link
              className="text-sm font-medium text-accent transition-colors duration-150 hover:text-accent-hover hover:underline"
              to="/tasks"
            >
              查看全部
            </Link>
          </div>
          {snapshot !== undefined && snapshot.active_tasks.length > 0 ? (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[620px] text-left text-sm">
                <thead className="bg-surface-muted text-xs text-muted">
                  <tr>
                    <th className="px-4 py-2 font-medium">任务类型</th>
                    <th className="px-4 py-2 font-medium">状态</th>
                    <th className="px-4 py-2 font-medium">Attempt</th>
                    <th className="px-4 py-2 text-right font-medium">进度</th>
                  </tr>
                </thead>
                <tbody>
                  {snapshot.active_tasks.map((task) => (
                    <tr key={task.id} className="border-t border-border">
                      <td className="px-4 py-2.5 font-mono text-xs">{task.kind}</td>
                      <td className="px-4 py-2.5">
                        <TaskStatusBadge state={task.state} />
                      </td>
                      <td className="px-4 py-2.5 tabular">{task.attempt_no}</td>
                      <td className="px-4 py-2.5 text-right tabular">
                        {task.progress === null
                          ? "阶段未知"
                          : `${Math.round(task.progress * 100)}%`}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="px-4 py-12 text-center text-sm text-secondary">
              当前没有正式 Snapshot 返回的活动任务。
            </div>
          )}
        </section>

        <section className="surface-panel p-4">
          <h2 className="font-semibold">系统组件</h2>
          <p className="mt-1 text-xs text-muted">来自 GET /health，不推导额外健康结论。</p>
          <dl className="mt-3 space-y-2">
            {health?.components.map((component) => (
              <div
                key={component.name}
                className="flex items-start justify-between gap-3 border-b border-border pb-2 last:border-0 last:pb-0"
              >
                <dt className="flex items-center gap-2 text-sm text-secondary">
                  <Database aria-hidden="true" className="size-3.5" />
                  {component.name}
                </dt>
                <dd className="max-w-[62%] break-words text-right font-mono text-xs text-ink">
                  {component.status}
                </dd>
              </div>
            ))}
          </dl>
        </section>
      </div>

      <section className="surface-panel p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="font-semibold">最近任务状态</h2>
            <p className="text-xs text-muted">
              基于当前 API 页最多 {tasks.length} 项；该数字不是全库任务总数。
            </p>
          </div>
          <span className="text-xs text-secondary">
            运行中/等待中 {active} · 异常 {failed}
          </span>
        </div>
        {tasks.length > 0 ? (
          <ul className="mt-3 divide-y divide-border">
            {tasks.slice(0, 8).map((task) => (
              <li key={task.id}>
                <Link
                  className="flex flex-wrap items-center gap-3 py-2.5 text-sm transition-colors duration-150 hover:text-accent"
                  to={`/tasks/${task.id}`}
                >
                  <span className="min-w-0 flex-1 truncate font-mono text-xs">{task.id}</span>
                  <span className="text-xs text-secondary">{task.kind}</span>
                  <TaskStatusBadge state={task.state} />
                  <span className="w-20 text-right text-xs text-muted">
                    {taskStateLabels[task.state]}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        ) : (
          <p className="py-8 text-center text-sm text-secondary">尚无正式任务记录。</p>
        )}
      </section>

      <section aria-label="未接入模块" className="grid gap-3 md:grid-cols-3">
        <UnavailableModule
          icon={Radio}
          title="直播与录制"
          description="直播业务 API 属于 M1，当前 Snapshot 明确返回空列表，不展示虚构直播统计。"
        />
        <UnavailableModule
          icon={Sparkles}
          title="知识与情报"
          description="知识库、事件、观点与报告尚未接入，当前不返回模拟内容或搜索结果。"
        />
        <UnavailableModule
          icon={WalletCards}
          title="预算与费用"
          description={
            snapshot?.budget.revision === 0
              ? "预算尚未配置；未用 0 支出冒充真实已结算数据。"
              : "预算接口已提供，但费用结算能力仍属于 M0-06。"
          }
        />
      </section>
    </div>
  );
}

function MetricCard({
  icon: Icon,
  label,
  value,
  note,
}: {
  icon: typeof Server;
  label: string;
  value: string;
  note: string;
}) {
  return (
    <div className="surface-panel p-4">
      <div className="flex items-center gap-2 text-xs text-muted">
        <Icon aria-hidden="true" className="size-4" />
        {label}
      </div>
      <div className="mt-2 text-[28px] leading-none font-semibold tabular">{value}</div>
      <div className="mt-2 line-clamp-2 text-xs text-secondary">{note}</div>
    </div>
  );
}

function UnavailableModule({
  icon: Icon,
  title,
  description,
}: {
  icon: typeof Radio;
  title: string;
  description: string;
}) {
  return (
    <div className="surface-panel p-4">
      <div className="flex items-center gap-2 font-semibold">
        <Icon aria-hidden="true" className="size-4 text-muted" />
        {title}
      </div>
      <p className="mt-2 text-sm text-secondary">{description}</p>
      <Badge className="mt-3">未接入</Badge>
    </div>
  );
}
