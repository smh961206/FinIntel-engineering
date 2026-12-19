import { DeleteRecord } from "../components/DeleteRecord";
import { DetailNotFound } from "../components/DetailNotFound";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DetailPageHeader } from "../components/DetailPageHeader";
import { Search, X, Pause, Play, RotateCcw, Square } from "lucide-react";
import { useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";

import { PageHeader } from "../components/PageHeader";
import { isProblemError } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { getHealth, runtimeMode } from "../api/session";
import {
  cancelTask,
  createFakeAITask,
  createFakeTask,
  getTask,
  listTasks,
  pauseTask,
  rerunTask,
  resumeTask,
  type FakeAITaskWrite,
  type Task,
} from "../api/tasks";
import { RowSkeletons, DetailSkeleton } from "../components/Loading";
import { RefreshLine } from "../components/ui/skeleton";
import { EmptyState, ErrorState, ForbiddenState, RefreshWarning } from "../components/states";
import { taskStateLabels, TaskStatusBadge, terminalTaskStates } from "../components/taskStatus";
import { Badge, StatusBadge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Select } from "../components/ui/select";
import { useSession } from "../session/SessionProvider";
import { TaskColumns, TaskIcon, TaskRow } from "./TaskRow";
import { TaskSummary, ExecutionHistory, TaskInfo, TaskIdentifier } from "./TaskDetails";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { controlLabels, taskTitle, taskPlatform } from "./taskPresentation";
import { Input } from "../components/ui/input";
import { useLayoutStore } from "../stores/layoutStore";

const taskStates = Object.keys(taskStateLabels) as Task["state"][];

function problemText(error: unknown): string {
  return isProblemError(error)
    ? `${error.problem.title}（${error.problem.code}）${error.problem.detail ?? ""}`
    : "请求失败，请检查本地 API 与网络连接。";
}

export function TasksPage() {
  const { taskId } = useParams();
  return taskId === undefined ? <TaskListPage /> : <TaskDetailPage key={taskId} taskId={taskId} />;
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

  const [search, setSearch] = useState("");
  const query = search.trim().toLowerCase();
  const matches = uniqueItems.filter((task) => {
    const platform = taskPlatform(task.kind);
    return [
      `#${task.id}`,
      task.kind,
      taskTitle(task.kind),
      platform === "bilibili" ? "B站" : platform === "douyin" ? "抖音" : "",
    ].some((value) => value.toLowerCase().includes(query));
  });
  const reset = () => {
    setSearch("");
    setStateFilter("");
  };

  return (
    <div className="@container space-y-5" data-testid="tasks-page">
      <PageHeader
        description="查看执行进度，关闭页面不影响后台任务"
        badge={
          fakeMode ? <Badge className="border-warning/35 text-warning">Fake 环境</Badge> : null
        }
      >
        {fakeMode ? (
          <>
            <Button
              variant="secondary"
              loading={createMutation.isPending}
              loadingLabel="创建中"
              onClick={() => createMutation.mutate()}
            >
              <Play aria-hidden="true" />
              创建 Fake 任务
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
              loading={createAIMutation.isPending}
              loadingLabel="排队中"
              onClick={() => createAIMutation.mutate()}
            >
              <Play aria-hidden="true" />
              运行 Fake AI Agent
            </Button>
          </>
        ) : null}
      </PageHeader>

      {createMutation.error !== null || createAIMutation.error !== null ? (
        <div
          role="alert"
          className="rounded-[6px] border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger"
        >
          创建失败：{problemText(createMutation.error ?? createAIMutation.error)}
        </div>
      ) : null}

      <section className="surface-panel relative overflow-hidden">
        <RefreshLine active={tasksQuery.isRefetching} />
        <div className="flex flex-wrap items-center justify-between gap-4 p-4 sm:px-5">
          <span className="sr-only" aria-live="polite" aria-busy={tasksQuery.isPending}>
            {matches.length}
            {tasksQuery.hasNextPage && !query ? "+" : ""}项
          </span>
          <div
            role="group"
            aria-label="快速筛选任务"
            className="flex rounded-lg bg-surface-muted p-1"
          >
            {(["", "RUNNING", "SUCCESS", "FAILED"] as const).map((value) => (
              <button
                type="button"
                key={value}
                aria-pressed={state === value}
                onClick={() => setStateFilter(value)}
                className="rounded-md px-2.5 py-1.5 text-xs font-medium text-secondary transition-colors hover:text-ink aria-pressed:bg-surface aria-pressed:text-ink aria-pressed:shadow-sm"
              >
                {value ? taskStateLabels[value] : "全部"}
              </button>
            ))}
          </div>
          <div className="flex w-full flex-wrap items-center gap-2 @[840px]:w-auto">
            <Select
              id="task-state-filter"
              aria-label="状态筛选"
              className="min-w-28"
              value={state}
              onChange={(event) => setStateFilter(event.target.value as Task["state"] | "")}
            >
              <option value="">全部状态</option>
              {taskStates.map((value) => (
                <option key={value} value={value}>
                  {taskStateLabels[value]}
                </option>
              ))}
            </Select>
            <div className="relative min-w-48 flex-1 @[840px]:w-64">
              <Search aria-hidden className="absolute top-2.5 left-3 size-4 text-muted" />
              <Input
                aria-label="搜索任务"
                placeholder="搜索任务类型或 ID"
                className="px-9"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Escape") setSearch("");
                }}
              />
              {search && (
                <Button
                  variant="ghost"
                  size="iconCompact"
                  aria-label="清空搜索"
                  className="absolute top-0.5 right-1"
                  onClick={() => setSearch("")}
                >
                  <X aria-hidden />
                </Button>
              )}
            </div>
          </div>
        </div>
        {tasksQuery.isPending ? (
          <>
            <TaskColumns />
            <RowSkeletons
              label="正在加载任务"
              layout="tasks"
              rows={5}
              className="border-t border-border"
            />
          </>
        ) : tasksQuery.error &&
          (!tasksQuery.data || (isProblemError(tasksQuery.error) && tasksQuery.error.forbidden)) ? (
          isProblemError(tasksQuery.error) && tasksQuery.error.forbidden ? (
            <ForbiddenState description={problemText(tasksQuery.error)} />
          ) : (
            <ErrorState
              title="任务列表加载失败"
              description={problemText(tasksQuery.error)}
              onRetry={() => void tasksQuery.refetch()}
              retrying={tasksQuery.isFetching}
            />
          )
        ) : (
          <>
            <RefreshWarning query={tasksQuery} label="任务" />
            {matches.length > 0 && <TaskColumns />}
            <div className="divide-y divide-border border-t border-border">
              {matches.map((task) => (
                <TaskRow key={task.id} task={task} />
              ))}
              {!matches.length && !query && !state ? (
                <EmptyState
                  title="暂无任务记录"
                  description="创建任务后，可在这里查看执行进度和结果。"
                />
              ) : (
                !matches.length && (
                  <div className="grid justify-items-center gap-3 px-4 py-14 text-center text-sm">
                    <h3 className="font-medium">
                      {query ? "已加载的任务中没有匹配结果" : "当前筛选下没有任务"}
                    </h3>
                    <Button size="compact" onClick={reset}>
                      清除筛选
                    </Button>
                  </div>
                )
              )}
            </div>
            {(tasksQuery.hasNextPage || query) && (
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-3 text-xs text-muted sm:px-5">
                <span>
                  已加载 {uniqueItems.length} 项{query ? "，在已加载任务中搜索" : ""}
                </span>
                {tasksQuery.isFetchNextPageError && (
                  <span role="alert" className="text-danger">
                    更多任务加载失败
                  </span>
                )}
                {tasksQuery.hasNextPage && (
                  <Button
                    size="compact"
                    disabled={tasksQuery.isFetching}
                    loading={tasksQuery.isFetchingNextPage}
                    loadingLabel="加载中"
                    onClick={() => void tasksQuery.fetchNextPage()}
                  >
                    {tasksQuery.isFetchNextPageError ? "重试加载" : "加载更多"}
                  </Button>
                )}
              </div>
            )}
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
  const invalidateTaskQueries = async () => {
    await Promise.all(
      [queryKeys.task(taskId), queryKeys.attempts(taskId), queryKeys.tasks, queryKeys.snapshot].map(
        (queryKey) => queryClient.invalidateQueries({ queryKey }),
      ),
    );
  };
  const action = useMutation({
    mutationFn: async (command: "pause" | "resume" | "cancel" | "rerun") => {
      const task = taskQuery.data;
      if (!task) throw new Error("任务不可用");
      if (command === "rerun") {
        const accepted = await rerunTask(taskId, csrfToken, {
          stage: task.kind,
          use_latest_config: true,
          reason: "用户从任务中心发起重跑",
        });
        return accepted.task_id;
      }
      await { pause: pauseTask, resume: resumeTask, cancel: cancelTask }[command](
        taskId,
        csrfToken,
      );
      return null;
    },
    onSuccess: async (newId) => {
      if (newId) {
        void invalidateTaskQueries();
        void navigate("/tasks/" + newId);
      } else await invalidateTaskQueries();
    },
  });

  if (
    !taskQuery.data ||
    (isProblemError(taskQuery.error) &&
      (taskQuery.error.status === 404 || taskQuery.error.forbidden))
  ) {
    if (isProblemError(taskQuery.error) && taskQuery.error.status === 404) {
      return <DetailNotFound backTo="/tasks" />;
    }
    return (
      <div className="@container space-y-5">
        {taskQuery.isPending ? (
          <DetailSkeleton layout="task" label="正在加载任务详情" />
        ) : (
          <ErrorState
            title="任务详情加载失败"
            description={problemText(taskQuery.error)}
            onRetry={() => void taskQuery.refetch()}
            retrying={taskQuery.isFetching}
          />
        )}
      </div>
    );
  }

  const task = taskQuery.data;
  const terminal = terminalTaskStates.includes(task.state);
  const paused = task.control === "paused" || task.control === "pause_requested";
  const cancelling = task.control === "cancel_requested";
  const compact = "@max-[32rem]:size-8 @max-[32rem]:px-0";
  const blocked =
    taskQuery.isError || action.isPending || (!terminal && (!task.cancel_allowed || cancelling));
  const confirmLabel = terminal ? "重跑" : "取消";
  return (
    <div className="@container relative space-y-5" data-testid="task-detail-page">
      <DetailPageHeader
        title={taskTitle(task.kind)}
        avatar={<TaskIcon kind={task.kind} large />}
        showAvatarOnMobile
        status={
          <>
            <TaskStatusBadge state={task.state} />
            {!terminal && task.control !== "none" && (
              <StatusBadge tone="warning">{controlLabels[task.control]}</StatusBadge>
            )}
          </>
        }
        actions={
          <>
            {!terminal && !cancelling && (
              <Button
                className={compact}
                disabled={taskQuery.isError || action.isPending}
                loading={
                  action.isPending &&
                  (action.variables === "pause" || action.variables === "resume")
                }
                title={paused ? "恢复" : "暂停"}
                onClick={() => action.mutate(paused ? "resume" : "pause")}
              >
                {paused ? <Play aria-hidden /> : <Pause aria-hidden />}
                <span className="@max-[32rem]:sr-only">{paused ? "恢复" : "暂停"}</span>
              </Button>
            )}
            <Dialog key={confirmLabel}>
              <DialogTrigger asChild>
                <Button
                  title={confirmLabel}
                  loading={
                    action.isPending &&
                    (action.variables === "cancel" || action.variables === "rerun")
                  }
                  variant={terminal ? "primary" : "danger"}
                  disabled={blocked}
                  className={compact}
                >
                  {terminal ? <RotateCcw aria-hidden /> : <Square aria-hidden />}
                  <span className="@max-[32rem]:sr-only">{confirmLabel}</span>
                </Button>
              </DialogTrigger>
              <DialogContent className="max-w-md">
                <DialogTitle>{confirmLabel}任务？</DialogTitle>
                <DialogDescription className="break-all">
                  {terminal
                    ? "将从 " + task.kind + " 阶段使用最新配置创建新任务，原任务记录会保留。"
                    : "将请求停止当前任务。已经执行的操作无法撤回。"}
                </DialogDescription>
                <div className="my-4 rounded-lg bg-surface-muted p-3 text-sm">
                  <p className="break-all font-medium">{taskTitle(task.kind)}</p>
                  <p className="mt-1 break-all font-mono text-xs text-muted">{task.id}</p>
                </div>
                <div className="flex justify-end gap-2">
                  <DialogClose asChild>
                    <Button>返回</Button>
                  </DialogClose>
                  <DialogClose asChild>
                    <Button
                      disabled={blocked}
                      variant={terminal ? "primary" : "danger"}
                      onClick={() => action.mutate(terminal ? "rerun" : "cancel")}
                    >
                      确认{confirmLabel}
                    </Button>
                  </DialogClose>
                </div>
              </DialogContent>
            </Dialog>
            <DeleteRecord
              kind="task"
              id={task.id}
              name={taskTitle(task.kind)}
              revision={task.revision}
              disabled={taskQuery.isError || action.isPending}
              blocker={terminal ? task.delete_blocker : "任务尚未结束，请等待任务结束后再删除。"}
            />
          </>
        }
      >
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          {taskTitle(task.kind) !== task.kind && (
            <>
              <span className="font-mono">{task.kind}</span>
              <span aria-hidden className="text-muted">
                ·
              </span>
            </>
          )}
          <TaskIdentifier id={task.id} />
        </div>
      </DetailPageHeader>
      <RefreshWarning query={taskQuery} label="任务详情" />
      {action.isPending && (
        <span role="status" className="sr-only">
          正在提交操作并更新任务状态…
        </span>
      )}
      {action.isError && (
        <p
          role="alert"
          className="break-words rounded-lg border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger"
        >
          操作失败：{problemText(action.error)}
        </p>
      )}
      <div className="relative">
        <RefreshLine active={action.isPending || taskQuery.isRefetching} />
        <TaskSummary task={task} />
      </div>
      <div className="grid items-start gap-4 @4xl:grid-cols-[minmax(0,1.65fr)_minmax(18rem,1fr)]">
        <ExecutionHistory taskId={task.id} />
        <TaskInfo task={task} />
      </div>
    </div>
  );
}
