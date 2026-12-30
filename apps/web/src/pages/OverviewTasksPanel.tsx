import { useQuery } from "@tanstack/react-query";
import { ChevronRight, ListChecks } from "lucide-react";
import { Link } from "react-router-dom";

import { queryKeys } from "../api/queryKeys";
import { listTasks, type Task } from "../api/tasks";
import { RowSkeletons } from "../components/Loading";
import { PanelTitle } from "../components/PanelHeader";
import { ReadFailure } from "../components/ReadFailure";

import { TaskCenterBadge } from "../components/taskStatus";
import { RefreshLine } from "../components/ui/skeleton";
import { cn, formatBeijingTime } from "../lib/utils";
import { TaskIcon } from "./TaskRow";
import { taskGuidance } from "./taskGuidance";
import {
  isPromptReviewKind,
  taskKindsForFilter,
  taskKindTitle,
  taskProgressLabel,
  taskSource,
  taskStatusInfo,
} from "./taskPresentation";

const previewLimit = 5;

function OverviewTaskRow({ task }: { task: Task }) {
  const kind = taskKindTitle(task);
  const subject = task.context?.content_title?.trim() || kind;
  const source = taskSource(task);
  const detail = [subject === kind ? null : kind, task.context?.simulated ? "模拟结果" : null]
    .filter(Boolean)
    .join(" · ");
  const updated = formatBeijingTime(task.updated_at);
  const percent = task.progress === null ? null : Math.round(task.progress * 100);
  const { controlled, reconcile, retry } = taskStatusInfo(task);
  const running = task.state === "RUNNING" && !controlled;
  const showProgress = percent !== null || running;
  const guidance =
    task.state === "FAILED" ||
    reconcile ||
    task.state === "WAITING_AUTH" ||
    task.state === "WAITING_BUDGET"
      ? taskGuidance(task)?.advice
      : retry
        ? "最早重试 " + formatBeijingTime(task.available_at)
        : null;

  return (
    <li>
      <Link
        to={"/tasks/" + task.id}
        title={[subject, detail, source, task.id].filter(Boolean).join(" · ")}
        className="group flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3 transition-colors hover:bg-surface-muted/50 focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent"
      >
        <TaskIcon kind={task.kind} stage={task.stage} platform={task.context?.platform} compact />
        <span className="grid min-w-0 flex-1 basis-40 gap-1">
          <span className="flex min-w-0 items-center gap-1.5">
            <span className="truncate text-sm font-medium text-ink group-hover:text-accent">
              {subject}
            </span>
            <span className="shrink-0 font-mono text-xs tabular-nums text-muted" title={task.id}>
              #{task.id.slice(0, 8)}
            </span>
          </span>
          <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-xs leading-5 text-secondary">
            {detail && <span>{detail}</span>}
            {source && <span>{source}</span>}
            <time dateTime={task.updated_at} className="tabular-nums text-muted">
              {updated}
            </time>
          </span>
          {guidance && <span className="text-xs leading-5 text-warning">{guidance}</span>}
        </span>
        {showProgress && (
          <span
            className={cn(
              "order-last flex w-full items-center gap-2 pl-10 text-xs tabular-nums text-secondary",
              "@[760px]:order-none @[760px]:ml-auto @[760px]:w-28 @[760px]:shrink-0 @[760px]:pl-0",
            )}
          >
            <span
              role="progressbar"
              aria-label={kind + "进度"}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={percent ?? undefined}
              className="h-1.5 min-w-12 flex-1 overflow-hidden rounded-full bg-surface-muted"
            >
              {percent === null ? (
                <span className="fi-track block h-full" />
              ) : (
                <span
                  className="block h-full rounded-full bg-accent"
                  style={{ width: `${percent}%` }}
                />
              )}
            </span>
            <span className="shrink-0">{taskProgressLabel(task)}</span>
          </span>
        )}
        <TaskCenterBadge task={task} />
        <ChevronRight
          aria-hidden
          className="size-4 shrink-0 text-muted transition-transform group-hover:translate-x-0.5 group-hover:text-accent"
        />
      </Link>
    </li>
  );
}

export function OverviewTasksPanel() {
  const query = useQuery({
    queryKey: [...queryKeys.tasks, "list", "overview", "attention"],
    queryFn: ({ signal }) =>
      listTasks({ focus: "attention", include_summary: true, limit: previewLimit, signal }),
    refetchInterval: 60000,
  });
  const first = query.data?.items ?? [];
  const total = query.data?.total_count ?? first.length;
  const reviews = first.filter((t) => isPromptReviewKind(t.kind));
  // 评测挤占首页时单独取直播处理和辅助任务，保留全局统计与原始详情链接。
  const supplement = total > first.length && reviews.length > 0;
  const business = useQuery({
    queryKey: [...queryKeys.tasks, "list", "overview", "business"],
    enabled: supplement,
    queryFn: ({ signal }) =>
      listTasks({
        focus: "attention",
        limit: previewLimit,
        signal,
        kinds: [...taskKindsForFilter("live"), ...taskKindsForFilter("support")].join(","),
      }),
    refetchInterval: 60000,
  });
  const regular = [
    ...new Map(
      [...first, ...(supplement && business.isSuccess ? business.data.items : [])]
        .filter((t) => !isPromptReviewKind(t.kind))
        .map((t) => [t.id, t]),
    ).values(),
  ].slice(0, previewLimit);
  const shownReviews = reviews.slice(0, previewLimit - regular.length);
  const groups = [
    { title: "业务任务", items: regular },
    { title: "提示词评测", items: shownReviews },
  ];
  const tasks = [...regular, ...shownReviews];
  const active = query.data?.summary?.active;
  const remaining = Math.max(0, total - tasks.length);

  return (
    <section
      aria-label="任务动态"
      aria-busy={query.isPending}
      className="@container surface-panel relative min-w-0 overflow-clip"
    >
      <RefreshLine active={query.isRefetching && !query.isPending} />
      <PanelTitle
        icon={ListChecks}
        title={total ? "需要处理 · " + String(total) : "任务动态"}
        link={total ? { to: "/tasks?focus=attention", label: "查看全部待处理" } : undefined}
        summary={
          query.data && (
            <Link
              to="/tasks?from=overview&state=active"
              className="inline-flex min-h-8 items-center gap-1 text-xs text-accent hover:underline"
            >
              {active == null ? "查看进行中任务" : String(active) + " 项进行中"}
              <ChevronRight aria-hidden className="size-3.5" />
            </Link>
          )
        }
      />
      {query.isPending ? (
        <RowSkeletons label="正在读取待处理任务" rows={3} layout="tasks" />
      ) : query.data ? (
        <>
          {query.isError && (
            <div className="border-b border-border px-4 py-3">
              <ReadFailure
                name="任务动态"
                stale
                retrying={query.isFetching}
                retry={() => void query.refetch()}
              />
            </div>
          )}
          {supplement && business.isError && (
            <ReadFailure
              name="业务任务"
              retrying={business.isFetching}
              retry={() => void business.refetch()}
            />
          )}
          {groups.map(
            (group) =>
              group.items.length > 0 && (
                <div key={group.title}>
                  <h3 className="border-y border-border bg-surface-muted/50 px-4 py-1.5 text-xs font-medium text-secondary">
                    {group.title}
                  </h3>
                  <ul aria-label={group.title} className="divide-y divide-border">
                    {group.items.map((task) => (
                      <OverviewTaskRow key={task.id} task={task} />
                    ))}
                  </ul>
                </div>
              ),
          )}
          {remaining > 0 && (
            <p className="border-t border-border px-4 py-2 text-xs text-muted">
              显示前 {tasks.length} 项，另有 {remaining} 项可在任务中心查看。
            </p>
          )}
        </>
      ) : (
        <div className="p-4">
          <ReadFailure
            name="任务动态"
            message="暂时无法读取任务动态"
            retrying={query.isFetching}
            retry={() => void query.refetch()}
          />
        </div>
      )}
    </section>
  );
}
