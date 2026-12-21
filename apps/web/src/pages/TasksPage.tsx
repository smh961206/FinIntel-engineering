import { Pagination } from "../components/Pagination";
import { cursorPageItems, useCursorPagination } from "../lib/usePagination";
import { DeleteRecord } from "../components/DeleteRecord";
import { DetailNotFound } from "../components/DetailNotFound";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { DetailPageHeader } from "../components/DetailPageHeader";
import { Layers, List, Pause, Play, Plus, RotateCcw, Search, Square, X } from "lucide-react";
import { useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";

import { PageHeader } from "../components/PageHeader";
import { isProblemError } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { getHealth, runtimeMode } from "../api/session";
import {
  cancelTask,
  getTask,
  listTasks,
  pauseTask,
  rerunTask,
  resumeTask,
  type Task,
} from "../api/tasks";
import { RowSkeletons, DetailSkeleton } from "../components/Loading";
import { RefreshLine } from "../components/ui/skeleton";
import { EmptyState, ErrorState, ForbiddenState, RefreshWarning } from "../components/states";
import { taskStateLabels, TaskStatusBadge, terminalTaskStates } from "../components/taskStatus";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Select } from "../components/ui/select";
import { useSession } from "../session/SessionProvider";
import { TaskColumns, TaskIcon, TaskRows } from "./TaskRow";
import {
  TaskSummary,
  TaskContent,
  ExecutionHistory,
  TaskIdentifier,
  TaskOutputs,
} from "./TaskDetails";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import {
  controlLabels,
  taskKinds,
  taskPlatform,
  taskSource,
  taskStateGroups,
  taskTitle,
} from "./taskPresentation";
import { Input } from "../components/ui/input";
import { useLayoutStore } from "../stores/layoutStore";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { useTabState } from "../stores/tabState";
import { formatBeijingTime } from "../lib/utils";
import { TaskCreateSheet } from "./TaskCreateSheet";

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
  const [createOpen, setCreateOpen] = useState(false);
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
  const [grouped, setGrouped] = useTabState("tasks.grouped", true);
  const [kind, setKind] = useTabState("tasks.kind", "");
  const [search, setSearch] = useTabState("tasks.search", "");
  const query = search.trim().toLowerCase();
  const keyword = useDebouncedValue(search.trim(), 220);
  // 接口按空白拆分关键词，同时检索中文类型名；本页再按 kind 排除同名标题。
  const typePrefix = taskKinds[kind] ? `${taskKinds[kind]} ` : "";
  const serverQuery = (typePrefix + keyword).trim().slice(0, 200);
  const tasksQuery = useInfiniteQuery({
    queryKey: [...queryKeys.tasks, "list", state, serverQuery],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      listTasks({
        limit: 25,
        signal,
        ...(pageParam === null ? {} : { cursor: pageParam }),
        ...(state === "" ? {} : { state }),
        ...(serverQuery ? { q: serverQuery } : {}),
      }),
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
  const fakeMode = healthQuery.data !== undefined && runtimeMode(healthQuery.data) === "fake";
  const pagination = useCursorPagination(
    "tasks.page",
    JSON.stringify([state, kind, search]),
    tasksQuery.data?.pages.length ?? 0,
    tasksQuery,
  );
  const uniqueItems = cursorPageItems(tasksQuery.data?.pages ?? [], pagination.page);

  const matches = uniqueItems.filter((task) => {
    if (kind && task.kind !== kind) return false;
    const platform = task.context?.platform ?? taskPlatform(task.kind);
    const fields = [
      `#${task.id}`,
      task.kind,
      taskTitle(task.kind),
      task.state,
      taskStateLabels[task.state],
      controlLabels[task.control],
      task.content_id ?? "",
      task.context?.content_title ?? "",
      task.context?.creator_name ?? "",
      taskSource(task),
      task.reason ?? "",
      task.available_at,
      formatBeijingTime(task.available_at),
      task.updated_at,
      formatBeijingTime(task.updated_at),
      platform === "bilibili" ? "B站" : platform === "douyin" ? "抖音" : "",
    ];
    return query
      .split(/\s+/)
      .every((term) => fields.some((value) => value.toLowerCase().includes(term)));
  });
  const reset = () => {
    setKind("");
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
          <Button variant="secondary" onClick={() => setCreateOpen(true)}>
            <Plus aria-hidden="true" />
            新建模拟任务
          </Button>
        ) : null}
      </PageHeader>

      {fakeMode && (
        <TaskCreateSheet
          open={createOpen}
          onOpenChange={setCreateOpen}
          csrfToken={csrfToken}
          onCreated={(taskId) => {
            setCreateOpen(false);
            void queryClient.invalidateQueries({ queryKey: queryKeys.tasks });
            void queryClient.invalidateQueries({ queryKey: queryKeys.snapshot });
            void navigate(`/tasks/${taskId}`);
          }}
        />
      )}

      <section className="surface-panel relative overflow-hidden">
        <RefreshLine active={tasksQuery.isRefetching} />
        <div className="p-4 sm:px-5">
          <span className="sr-only" aria-live="polite" aria-busy={tasksQuery.isPending}>
            本页 {matches.length} 项
          </span>
          <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 @[820px]:flex @[820px]:gap-3">
            <div className="relative row-start-2 min-w-0 @[820px]:order-last @[820px]:w-72">
              <Search aria-hidden className="absolute top-2.5 left-3 size-4 text-muted" />
              <Input
                aria-label="搜索任务"
                maxLength={200 - typePrefix.length}
                placeholder="搜索任务、博主、直播标题或编号"
                className="px-9"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Escape" && !event.nativeEvent.isComposing) setSearch("");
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
            <div className="col-span-full grid min-w-0 flex-1 grid-cols-[minmax(0,4fr)_minmax(0,5fr)] gap-2 [&>span]:min-w-0 @[820px]:flex @[820px]:gap-3">
              <Select
                id="task-state-filter"
                aria-label="状态筛选"
                className="w-full min-w-0 truncate @[820px]:w-36"
                value={state}
                onChange={(event) => setStateFilter(event.target.value as Task["state"] | "")}
              >
                <option value="">全部状态</option>
                {taskStateGroups.map((group) => (
                  <optgroup key={group.label} label={group.label}>
                    {group.states.map((value) => (
                      <option key={value} value={value}>
                        {taskStateLabels[value]}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </Select>
              <Select
                aria-label="任务类型筛选"
                className="w-full min-w-0 truncate @[820px]:w-48"
                value={kind}
                onChange={(event) => setKind(event.target.value)}
              >
                <option value="">全部任务类型</option>
                {Object.entries(taskKinds).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </Select>
            </div>
            <div
              role="group"
              aria-label="任务视图"
              className="col-start-2 row-start-2 flex rounded-lg bg-surface-muted p-1"
            >
              {(
                [
                  [true, "分组", Layers],
                  [false, "平铺", List],
                ] as const
              ).map(([value, label, Icon]) => (
                <button
                  key={label}
                  type="button"
                  aria-pressed={grouped === value}
                  className="flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium text-secondary transition-colors hover:text-ink aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm"
                  onClick={() => setGrouped(value)}
                >
                  <Icon aria-hidden className="hidden size-3.5 @[420px]:block" />
                  {label}
                </button>
              ))}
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
            <div className="divide-y divide-border border-t border-border">
              <TaskRows tasks={matches} grouped={grouped} />
              {!matches.length && !query && !state && !kind ? (
                <EmptyState
                  title="暂无任务记录"
                  description="创建任务后，可在这里查看执行进度和结果。"
                />
              ) : (
                !matches.length && (
                  <div className="grid justify-items-center gap-3 px-4 py-14 text-center text-sm">
                    <h3 className="font-medium">
                      {query ? "没有匹配的任务" : "当前筛选下没有任务"}
                    </h3>
                    <Button size="compact" onClick={reset}>
                      清除筛选
                    </Button>
                  </div>
                )
              )}
            </div>
            <Pagination {...pagination.controls} />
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
        avatar={<TaskIcon kind={task.kind} platform={task.context?.platform} large />}
        showAvatarOnMobile
        status={<TaskStatusBadge state={task.state} control={terminal ? "none" : task.control} />}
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
              <DialogContent variant="confirm">
                <DialogHeader>
                  <DialogTitle>{confirmLabel}任务？</DialogTitle>
                </DialogHeader>
                <DialogBody>
                  <DialogDescription className="break-all">
                    {terminal
                      ? "将从 " + task.kind + " 阶段使用最新配置创建新任务，原任务记录会保留。"
                      : "将请求停止当前任务。已经执行的操作无法撤回。"}
                  </DialogDescription>
                  <div className="my-4 rounded-lg bg-surface-muted p-3 text-sm">
                    <p className="break-all font-medium">{taskTitle(task.kind)}</p>
                    <p className="mt-1 break-all font-mono text-xs text-muted">{task.id}</p>
                  </div>
                </DialogBody>
                <DialogFooter>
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
                </DialogFooter>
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
      <div className="relative grid items-start gap-4 @4xl:grid-cols-[minmax(0,1.45fr)_minmax(20rem,1fr)]">
        <RefreshLine active={action.isPending || taskQuery.isRefetching} />
        <div className="min-w-0 space-y-4">
          <TaskContent task={task} />
          <TaskOutputs task={task} />
        </div>
        <div className="min-w-0 space-y-4">
          <TaskSummary task={task} />
          <ExecutionHistory taskId={task.id} />
        </div>
      </div>
    </div>
  );
}
