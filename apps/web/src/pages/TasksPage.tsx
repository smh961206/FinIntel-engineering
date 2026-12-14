import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ChevronRight,
  ListChecks,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Square,
} from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { isProblemError } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { getHealth, runtimeMode } from "../api/session";
import {
  cancelTask,
  createFakeAITask,
  createFakeTask,
  getTask,
  listAttempts,
  listTasks,
  pauseTask,
  rerunTask,
  resumeTask,
  type FakeAITaskWrite,
  type Task,
} from "../api/tasks";
import {
  EmptyState,
  ErrorState,
  ForbiddenState,
  LoadingState,
  TableLoadingState,
} from "../components/states";
import { taskStateLabels, TaskStatusBadge, terminalTaskStates } from "../components/taskStatus";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Select } from "../components/ui/select";
import { useSession } from "../session/SessionProvider";
import { formatBeijingTime } from "../lib/utils";
import { useLayoutStore } from "../stores/layoutStore";

const taskStates = Object.keys(taskStateLabels) as Task["state"][];

function problemText(error: unknown): string {
  return isProblemError(error)
    ? `${error.problem.title}（${error.problem.code}）${error.problem.detail ?? ""}`
    : "请求失败，请检查本地 API 与网络连接。";
}

export function TasksPage() {
  const { taskId } = useParams();
  return taskId === undefined ? <TaskListPage /> : <TaskDetailPage taskId={taskId} />;
}

function TaskListPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { csrfToken } = useSession();
  const [searchParams, setSearchParams] = useSearchParams();
  const [aiScenario, setAiScenario] = useState<FakeAITaskWrite["scenario"]>("success");
  const persistedState = useLayoutStore((store) => store.taskStateFilter);
  const setPersistedState = useLayoutStore((store) => store.setTaskStateFilter);
  const requestedState = searchParams.get("state");
  const state: Task["state"] | "" =
    requestedState !== null && taskStates.includes(requestedState as Task["state"])
      ? (requestedState as Task["state"])
      : taskStates.includes(persistedState as Task["state"])
        ? (persistedState as Task["state"])
        : "";
  const setStateFilter = (nextState: Task["state"] | "") => {
    setPersistedState(nextState);
    const next = new URLSearchParams(searchParams);
    if (nextState === "") {
      next.delete("state");
    } else {
      next.set("state", nextState);
    }
    setSearchParams(next, { replace: true });
  };
  const healthQuery = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
  });
  const tasksQuery = useInfiniteQuery({
    queryKey: [...queryKeys.tasks, "list", state],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      listTasks({
        limit: 25,
        signal,
        ...(pageParam === null ? {} : { cursor: pageParam }),
        ...(state === "" ? {} : { state }),
      }),
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
  const createMutation = useMutation({
    mutationFn: () =>
      createFakeTask(csrfToken, {
        work_ms: 2_500,
        steps: 12,
        mode: "success",
      }),
    onSuccess: (accepted) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.tasks });
      void queryClient.invalidateQueries({ queryKey: queryKeys.snapshot });
      void navigate(`/tasks/${accepted.task_id}`);
    },
  });
  const createAIMutation = useMutation({
    mutationFn: () =>
      createFakeAITask(csrfToken, {
        question: "总结 Fake 知识库中的示例观点。",
        scenario: aiScenario,
      }),
    onSuccess: (accepted) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.tasks });
      void queryClient.invalidateQueries({ queryKey: queryKeys.snapshot });
      void navigate(`/tasks/${accepted.task_id}`);
    },
  });
  const fakeMode = healthQuery.data !== undefined && runtimeMode(healthQuery.data) === "fake";
  const items = tasksQuery.data?.pages.flatMap((page) => page.items) ?? [];
  const uniqueItems = [...new Map(items.map((task) => [task.id, task])).values()];

  if (tasksQuery.isPending) {
    return <TableLoadingState />;
  }

  if (tasksQuery.error !== null) {
    if (isProblemError(tasksQuery.error) && tasksQuery.error.forbidden) {
      return <ForbiddenState description={problemText(tasksQuery.error)} />;
    }
    return (
      <ErrorState
        title="任务列表加载失败"
        description={problemText(tasksQuery.error)}
        onRetry={() => void tasksQuery.refetch()}
      />
    );
  }

  return (
    <div className="space-y-4" data-testid="tasks-page">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <ListChecks aria-hidden="true" className="size-5 text-accent" />
            <h1 className="text-2xl leading-[1.3] font-semibold">任务中心</h1>
            {fakeMode ? <Badge className="border-warning/35 text-warning">Fake 环境</Badge> : null}
          </div>
          <p className="mt-1 text-sm text-secondary">
            Task/Attempt 为业务权威；页面刷新或关闭不会控制后台任务。
          </p>
        </div>
        {fakeMode ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              disabled={createMutation.isPending}
              onClick={() => createMutation.mutate()}
            >
              <Play aria-hidden="true" />
              {createMutation.isPending ? "正在创建…" : "创建 Fake 任务"}
            </Button>
            <Select
              aria-label="Fake AI 场景"
              value={aiScenario}
              onChange={(event) => setAiScenario(event.target.value as FakeAITaskWrite["scenario"])}
            >
              <option value="success">AI 成功与费用结算</option>
              <option value="budget_exhausted">AI 预算耗尽</option>
              <option value="unknown_cost">AI 未知费用</option>
            </Select>
            <Button
              variant="primary"
              disabled={createAIMutation.isPending}
              onClick={() => createAIMutation.mutate()}
            >
              <Play aria-hidden="true" />
              {createAIMutation.isPending ? "Agent 排队中…" : "运行 Fake AI Agent"}
            </Button>
          </div>
        ) : null}
      </div>

      {createMutation.error !== null || createAIMutation.error !== null ? (
        <div
          role="alert"
          className="rounded-[6px] border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger"
        >
          创建失败：{problemText(createMutation.error ?? createAIMutation.error)}
        </div>
      ) : null}

      <section className="surface-panel overflow-hidden">
        <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-3">
          <label htmlFor="task-state-filter" className="text-sm font-medium">
            状态筛选
          </label>
          <Select
            id="task-state-filter"
            value={state}
            onChange={(event) => setStateFilter(event.target.value as Task["state"] | "")}
          >
            <option value="">全部状态</option>
            {taskStates.map((taskState) => (
              <option key={taskState} value={taskState}>
                {taskStateLabels[taskState]} · {taskState}
              </option>
            ))}
          </Select>
          <Button
            variant="ghost"
            size="compact"
            onClick={() => void tasksQuery.refetch()}
            aria-label="刷新任务列表"
          >
            <RefreshCw aria-hidden="true" />
            刷新
          </Button>
          <span className="ml-auto text-xs text-muted">
            已加载 {uniqueItems.length} 项，采用游标分页
          </span>
        </div>

        {uniqueItems.length === 0 ? (
          <EmptyState
            title="当前筛选下没有任务"
            description={
              fakeMode
                ? "可在 Fake 环境创建测试任务，验证 Outbox、Worker 与实时更新链路。"
                : "没有符合当前正式 API 筛选条件的任务记录。"
            }
          />
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[900px] text-left text-sm">
                <thead className="sticky top-0 bg-surface-muted text-xs text-muted">
                  <tr>
                    <th className="px-4 py-2.5 font-medium">任务 ID</th>
                    <th className="px-4 py-2.5 font-medium">类型</th>
                    <th className="px-4 py-2.5 font-medium">状态</th>
                    <th className="px-4 py-2.5 font-medium">控制</th>
                    <th className="px-4 py-2.5 text-right font-medium">Attempt</th>
                    <th className="px-4 py-2.5 text-right font-medium">进度</th>
                    <th className="px-4 py-2.5 text-right font-medium">更新时间</th>
                    <th className="px-4 py-2.5" />
                  </tr>
                </thead>
                <tbody>
                  {uniqueItems.map((task) => (
                    <tr
                      key={task.id}
                      className="group border-t border-border transition-colors duration-150 ease-out hover:bg-surface-muted/60"
                    >
                      <td className="max-w-64 px-4 py-2.5">
                        <Link
                          to={`/tasks/${task.id}`}
                          className="block truncate font-mono text-xs text-accent hover:underline"
                        >
                          {task.id}
                        </Link>
                      </td>
                      <td className="px-4 py-2.5 font-mono text-xs">{task.kind}</td>
                      <td className="px-4 py-2.5">
                        <TaskStatusBadge state={task.state} />
                      </td>
                      <td className="px-4 py-2.5 text-xs text-secondary">{task.control}</td>
                      <td className="px-4 py-2.5 text-right tabular">{task.attempt_no}</td>
                      <td className="px-4 py-2.5 text-right tabular">
                        {task.progress === null ? "—" : `${Math.round(task.progress * 100)}%`}
                      </td>
                      <td className="px-4 py-2.5 text-right text-xs tabular text-secondary">
                        {formatBeijingTime(task.updated_at)}
                      </td>
                      <td className="px-4 py-2.5">
                        <Link
                          to={`/tasks/${task.id}`}
                          aria-label={`查看任务 ${task.id}`}
                          className="grid size-7 place-items-center rounded-[4px] text-muted group-hover:bg-surface hover:text-accent"
                        >
                          <ChevronRight aria-hidden="true" className="size-4" />
                        </Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="flex justify-center border-t border-border p-3">
              {tasksQuery.hasNextPage ? (
                <Button
                  disabled={tasksQuery.isFetchingNextPage}
                  onClick={() => void tasksQuery.fetchNextPage()}
                >
                  {tasksQuery.isFetchingNextPage ? "正在加载…" : "加载下一页"}
                </Button>
              ) : (
                <span className="text-xs text-muted">已到达当前筛选的末页</span>
              )}
            </div>
          </>
        )}
      </section>
    </div>
  );
}

function TaskDetailPage({ taskId }: { taskId: string }) {
  const queryClient = useQueryClient();
  const { csrfToken } = useSession();
  const navigate = useNavigate();
  const taskQuery = useQuery({
    queryKey: queryKeys.task(taskId),
    queryFn: ({ signal }) => getTask(taskId, signal),
  });
  const attemptsQuery = useQuery({
    queryKey: queryKeys.attempts(taskId),
    queryFn: ({ signal }) => listAttempts(taskId, signal),
  });

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.task(taskId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.attempts(taskId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.tasks });
    void queryClient.invalidateQueries({ queryKey: queryKeys.snapshot });
  };

  const pauseMutation = useMutation({
    mutationFn: () => pauseTask(taskId, csrfToken),
    onSuccess: refresh,
  });
  const resumeMutation = useMutation({
    mutationFn: () => resumeTask(taskId, csrfToken),
    onSuccess: refresh,
  });
  const cancelMutation = useMutation({
    mutationFn: () => cancelTask(taskId, csrfToken),
    onSuccess: refresh,
  });
  const rerunMutation = useMutation({
    mutationFn: (task: Task) =>
      rerunTask(taskId, csrfToken, {
        stage: task.kind,
        use_latest_config: true,
        reason: "用户从任务中心发起重跑",
      }),
    onSuccess: (accepted) => {
      refresh();
      void navigate(`/tasks/${accepted.task_id}`);
    },
  });

  if (taskQuery.isPending) {
    return <LoadingState label="正在加载任务详情与 Attempt" />;
  }
  if (taskQuery.error !== null) {
    const notFound = isProblemError(taskQuery.error) && taskQuery.error.status === 404;
    return notFound ? (
      <div className="space-y-3">
        <ErrorState title="任务不存在或已不可用" description={problemText(taskQuery.error)} />
        <div className="flex justify-center">
          <Button asChild variant="primary">
            <Link to="/tasks">返回任务中心</Link>
          </Button>
        </div>
      </div>
    ) : (
      <ErrorState
        title="任务详情加载失败"
        description={problemText(taskQuery.error)}
        onRetry={() => void taskQuery.refetch()}
      />
    );
  }

  const task = taskQuery.data;
  const attempts = attemptsQuery.data?.items ?? [];
  const terminal = terminalTaskStates.includes(task.state);
  const paused = task.control === "paused" || task.control === "pause_requested";
  const actionError =
    pauseMutation.error ?? resumeMutation.error ?? cancelMutation.error ?? rerunMutation.error;

  return (
    <div className="space-y-4" data-testid="task-detail-page">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <Link
            to="/tasks"
            className="mb-2 inline-flex items-center gap-1 text-xs text-secondary transition-colors duration-150 hover:text-accent"
          >
            <ArrowLeft aria-hidden="true" className="size-3.5" />
            返回任务中心
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-2xl leading-[1.3] font-semibold">任务详情</h1>
            <TaskStatusBadge state={task.state} />
            <Badge>{task.control}</Badge>
          </div>
          <p className="mt-1 break-all font-mono text-xs text-muted">{task.id}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            disabled={terminal || paused || pauseMutation.isPending}
            onClick={() => pauseMutation.mutate()}
          >
            <Pause aria-hidden="true" />
            暂停
          </Button>
          <Button
            disabled={!paused || resumeMutation.isPending}
            onClick={() => resumeMutation.mutate()}
          >
            <Play aria-hidden="true" />
            恢复
          </Button>
          <Button
            variant="danger"
            disabled={!task.cancel_allowed || cancelMutation.isPending}
            onClick={() => cancelMutation.mutate()}
          >
            <Square aria-hidden="true" />
            取消
          </Button>
          <Button
            disabled={!terminal || rerunMutation.isPending}
            onClick={() => rerunMutation.mutate(task)}
          >
            <RotateCcw aria-hidden="true" />
            重跑
          </Button>
        </div>
      </div>

      {actionError !== null ? (
        <div
          role="alert"
          className="rounded-[6px] border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger"
        >
          操作失败：{problemText(actionError)}
        </div>
      ) : null}

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(280px,0.7fr)]">
        <section className="surface-panel">
          <div className="border-b border-border px-4 py-3">
            <h2 className="font-semibold">任务状态</h2>
          </div>
          <dl className="grid gap-x-6 gap-y-4 p-4 sm:grid-cols-2">
            <Detail label="任务类型" value={task.kind} mono />
            <Detail label="状态" value={task.state} mono />
            <Detail label="控制" value={task.control} mono />
            <Detail label="Attempt" value={String(task.attempt_no)} />
            <Detail
              label="进度"
              value={task.progress === null ? "阶段未知" : `${Math.round(task.progress * 100)}%`}
            />
            <Detail label="版本" value={String(task.revision)} />
            <Detail label="可取消" value={task.cancel_allowed ? "是" : "否"} />
            <Detail label="更新时间" value={formatBeijingTime(task.updated_at)} />
            <Detail label="可用时间" value={formatBeijingTime(task.available_at)} />
            <Detail label="关联内容" value={task.content_id ?? "无"} mono />
          </dl>
        </section>

        <section className="surface-panel p-4">
          <h2 className="font-semibold">错误与缺失信息</h2>
          <p className="mt-1 text-xs text-muted">
            来自持久 Task 与 Attempt，不展示堆栈或敏感参数。
          </p>
          <div className="mt-3 space-y-3 text-sm">
            <div>
              <div className="text-xs text-muted">原因</div>
              <p className="mt-1 break-words text-secondary">{task.reason ?? "未提供"}</p>
            </div>
            <div>
              <div className="text-xs text-muted">缺失输入</div>
              <p className="mt-1 break-words text-secondary">
                {task.missing_inputs.length > 0 ? task.missing_inputs.join("、") : "无"}
              </p>
            </div>
            <div>
              <div className="text-xs text-muted">结果版本</div>
              <p className="mt-1 break-all font-mono text-xs text-secondary">
                {task.result_version_ids.length > 0
                  ? task.result_version_ids.join("、")
                  : "尚未产生"}
              </p>
            </div>
          </div>
        </section>
      </div>

      <section className="surface-panel overflow-hidden">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div>
            <h2 className="font-semibold">Attempt</h2>
            <p className="text-xs text-muted">LEASE、错误码与真实执行记录</p>
          </div>
          <Button variant="ghost" size="compact" onClick={() => void attemptsQuery.refetch()}>
            <RefreshCw aria-hidden="true" />
            刷新
          </Button>
        </div>
        {attemptsQuery.isPending ? (
          <TableLoadingState />
        ) : attempts.length === 0 ? (
          <EmptyState title="尚无 Attempt" description="任务可能仍在排队，或尚未被 Worker 认领。" />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[680px] text-left text-sm">
              <thead className="bg-surface-muted text-xs text-muted">
                <tr>
                  <th className="px-4 py-2.5 font-medium">Attempt</th>
                  <th className="px-4 py-2.5 font-medium">状态</th>
                  <th className="px-4 py-2.5 font-medium">开始</th>
                  <th className="px-4 py-2.5 font-medium">结束</th>
                  <th className="px-4 py-2.5 font-medium">错误码</th>
                </tr>
              </thead>
              <tbody>
                {attempts.map((attempt) => (
                  <tr key={attempt.id} className="border-t border-border">
                    <td className="px-4 py-2.5 tabular">{attempt.attempt_no}</td>
                    <td className="px-4 py-2.5 font-mono text-xs">{attempt.state}</td>
                    <td className="px-4 py-2.5 text-xs text-secondary">
                      {attempt.started_at === null ? "—" : formatBeijingTime(attempt.started_at)}
                    </td>
                    <td className="px-4 py-2.5 text-xs text-secondary">
                      {attempt.ended_at === null ? "—" : formatBeijingTime(attempt.ended_at)}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-xs text-danger">
                      {attempt.error_code ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

function Detail({ label, value, mono = false }: { label: string; value: string; mono?: boolean }) {
  return (
    <div>
      <dt className="text-xs text-muted">{label}</dt>
      <dd className={mono ? "mt-1 break-all font-mono text-xs" : "mt-1 text-sm"}>{value}</dd>
    </div>
  );
}
