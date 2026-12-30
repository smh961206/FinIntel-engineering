import { SearchInput } from "../components/ui/search-input";
import { SegmentedControl } from "../components/ui/segmented-control";
import { measureToolbar } from "../lib/stickyOffset";
import { Pagination } from "../components/Pagination";
import { cursorPageItems, useCursorPagination } from "../lib/usePagination";
import { DetailNotFound } from "../components/DetailNotFound";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { DetailPageHeader } from "../components/DetailPageHeader";
import {
  ArrowLeft,
  ArrowUpRight,
  Layers,
  Files,
  FileText,
  List,
  Plus,
  RadioTower,
  SquarePlay,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { billingCall, useBillReturn } from "./billingNavigation";
import { Link, useNavigate, useParams, useSearchParams, useLocation } from "react-router-dom";

import { PageHeader } from "../components/PageHeader";
import { isProblemError } from "../api/client";
import { getLive, getLiveSummary } from "../api/live";
import { queryKeys } from "../api/queryKeys";
import { getHealth, runtimeMode } from "../api/session";
import { getTask, listTasks, type Task } from "../api/tasks";
import { PlatformLogo } from "../components/PlatformLogo";
import { ReadFailure } from "../components/ReadFailure";
import { RowSkeletons, DetailSkeleton } from "../components/Loading";
import { RefreshLine, Skeleton } from "../components/ui/skeleton";
import { EmptyState, ErrorState, ForbiddenState, RefreshWarning } from "../components/states";
import { taskStateLabels, TaskCenterBadge } from "../components/taskStatus";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Dialog } from "../components/ui/dialog";
import { Select } from "../components/ui/select";
import { useSession } from "../session/SessionProvider";
import { TaskArchiveSelection } from "./TaskArchiveSelection";
import { TaskColumns, TaskIcon, TaskRows } from "./TaskRow";
import { TaskIdentifier, TaskMoreDetailsButton, TaskPanels } from "./TaskDetails";
import { canTraceSlice, sliceReturn, reopenSlice } from "./taskSliceNavigation";
import { visibleSession } from "./taskGuidance";
import { useReviewReturn } from "./promptReviewNavigation";
import {
  taskLiveLink,
  recoveryReturn,
  isPromptReviewKind,
  isTaskKindGroup,
  promptReviewSourceLabel,
  taskKindTitle,
  taskKindsForFilter,
  taskSections,
  taskScopeLabel,
  taskStateFilters,
  taskStatesForFilter,
} from "./taskPresentation";
import { useUsageOrigin } from "./usePromptUsageOrigin";
import { UsageBar } from "./PromptUsageControls";
import { TaskSessionPicker } from "./TaskSessionPicker";
import { TaskSummaryBar } from "./TaskSummaryBar";
import { TaskFilterViews, TaskKindOptions } from "./TaskFilterViews";
import {
  hasSummary,
  readTaskSort,
  taskSortLabels,
  taskChips,
  taskPageScope,
  taskFilterQuery,
} from "./taskFilters";
import { viewState } from "./taskViews";
import { useTaskListScope, useTaskPageRestore } from "./taskListScope";
import { TaskCreateSheet } from "./TaskCreateSheet";
import { platform } from "./creatorConfig";
import { SessionStatusBadge } from "./live/SessionInfo";
import { formatBeijingTime } from "../lib/utils";
import { sessionTimes } from "./live/sessionPresentation";
import { liveTitle } from "./live/sessionTitle";
import { readSessionFilter, sliceLabel } from "./live/sessionTasks";

const taskStates = Object.keys(taskStateLabels) as Task["state"][];

function problemText(error: unknown): string {
  return isProblemError(error)
    ? `${error.problem.title}（${error.problem.code}）${error.problem.detail ?? ""}`
    : "请求失败，请检查本地 API 与网络连接。";
}

function TaskFilterChip({
  label,
  hint,
  onRemove,
  danger = false,
}: {
  label: string;
  hint: string;
  onRemove: () => void;
  danger?: boolean;
}) {
  return (
    <Button
      size="compact"
      className={`h-7 max-w-full min-w-0 pointer-coarse:min-h-11 gap-1 rounded-full px-2 [&_svg]:size-3.5 ${
        danger
          ? "border-danger/25 bg-danger/10 text-danger hover:border-danger/40 hover:bg-danger/15"
          : "border-accent/20 text-accent"
      }`}
      aria-label={`清除「${label}」筛选`}
      title={hint}
      onClick={onRemove}
    >
      <span className="truncate">{label}</span>
      <X aria-hidden />
    </Button>
  );
}

function useTaskLiveOrigin(sessionId: string) {
  return useQuery({
    enabled: !!sessionId,
    queryKey: ["live", "detail", sessionId],
    queryFn: ({ signal }) => getLive(sessionId, signal),
    refetchInterval: 15000,
  });
}

function LiveOriginInfo({
  sessionId,
  query,
}: {
  sessionId: string;
  query: ReturnType<typeof useTaskLiveOrigin>;
}) {
  const identifier = (
    <span className="shrink-0 font-mono text-xs tabular-nums text-muted" title={sessionId}>
      #{sessionId.slice(0, 8)}
    </span>
  );
  if (query.isPending)
    return (
      <div role="status" aria-label="正在读取本场直播信息" className="grid min-w-0 gap-1.5 py-0.5">
        {identifier}
        <Skeleton className="h-3 w-64 max-w-full" />
      </div>
    );
  if (query.data?.id !== sessionId)
    return (
      <div className="grid min-w-0 gap-1 py-0.5">
        {identifier}
        <ReadFailure
          name="本场直播信息"
          retrying={query.isFetching}
          retry={() => void query.refetch()}
        />
      </div>
    );
  const session = query.data;
  const times = sessionTimes(session);
  const creator = session.creator_name?.trim() || session.platform_nickname?.trim() || "博主未获取";
  return (
    <div className="grid min-w-0 gap-1">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <span
          className="min-w-0 break-words text-sm font-semibold leading-5 text-ink"
          title={liveTitle(session)}
        >
          {liveTitle(session)}
        </span>
        {identifier}
        <SessionStatusBadge session={session} inLink />
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs leading-5 text-secondary">
        <span className="inline-flex min-w-0 items-center gap-1.5">
          <PlatformLogo platform={session.platform} compact />
          <span>{platform[session.platform]}</span>
          <span aria-hidden className="text-muted">
            ·
          </span>
          <span className="min-w-0 break-words" title={creator}>
            {creator}
          </span>
        </span>
        <span aria-hidden className="text-muted">
          ·
        </span>
        <time
          dateTime={times.time}
          title={`${times.startKind} ${formatBeijingTime(times.time, "exact")}`}
          className="max-w-full tabular-nums"
        >
          {times.startKind} {times.start}
        </time>
      </div>
      {query.isError && (
        <ReadFailure
          name="本场直播信息"
          stale
          retrying={query.isFetching}
          retry={() => void query.refetch()}
        />
      )}
    </div>
  );
}

export function TasksPage() {
  const { taskId } = useParams();
  return taskId === undefined ? <TaskListPage /> : <TaskDetailPage key={taskId} taskId={taskId} />;
}

function TaskListPage() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { csrfToken } = useSession();
  const [createOpen, setCreateOpen] = useState(false);
  const {
    scope,
    filters,
    focus,
    setFocus,
    removeFilters,
    hasAdvanced,
    invalidFilters,
    today,
    state,
    stateGroup,
    kind,
    search,
    query,
    serverQuery,
    picked,
    pickSession,
    usage,
    changeUsage,
    removeUsage,
    liveSessionId,
    overview,
    invalidOverview,
    unrecovered,
    sequence,
    invalidScope,
    collapsed,
    setCollapsed,
    setKind,
    setSearch,
    setStateFilter,
    applyView,
    clearFilters,
    grouped,
    setGrouped,
    sort,
    setSort,
    pageKey,
    removeSequence,
    removeUnrecovered,
    restore,
    restoring,
  } = useTaskListScope();
  const origin = useUsageOrigin(invalidScope ? null : usage);
  const ready = !invalidScope && (!usage || !!origin.title);
  const liveOrigin = useTaskLiveOrigin(ready ? liveSessionId : "");
  const exactState = taskStates.includes(state as Task["state"]);
  const healthQuery = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
  });
  const advancedQuery = {
    ...taskFilterQuery(filters, today),
    ...(usage ? { prompt_usage: usage.usage, prompt_version_id: usage.version } : {}),
    ...(sort === "created" ? {} : { sort }),
  };
  const tasksQuery = useInfiniteQuery({
    enabled: ready,
    queryKey: [
      ...queryKeys.tasks,
      "list",
      state,
      kind,
      serverQuery,
      liveSessionId,
      unrecovered,
      sequence,
      today,
      advancedQuery,
    ],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => {
      const states = exactState ? [] : taskStatesForFilter(state);
      const kinds = taskKindsForFilter(kind);
      return listTasks({
        limit: 25,
        include_summary: true,
        signal,
        ...advancedQuery,
        ...(pageParam === null ? {} : { cursor: pageParam }),
        ...(isTaskKindGroup(kind) ? { kinds: kinds.join(",") } : kind ? { kind } : {}),
        ...(exactState
          ? { state: state as Task["state"] }
          : states.length
            ? { states: states.join(",") }
            : {}),
        ...(serverQuery ? { q: [advancedQuery.q, serverQuery].filter(Boolean).join(" ") } : {}),
        ...(liveSessionId ? { live_session_id: liveSessionId } : {}),
        ...(unrecovered ? { unrecovered: true } : {}),
        ...(sequence !== null ? { sequence } : {}),
      });
    },
    getNextPageParam: (lastPage) =>
      (usage &&
        (lastPage.prompt_usage !== usage.usage || lastPage.prompt_version_id !== usage.version)) ||
      (hasAdvanced && !hasSummary(lastPage.summary)) ||
      (sort !== "created" && lastPage.sort !== sort)
        ? undefined
        : (lastPage.next_cursor ?? undefined),
  });
  const fakeMode = healthQuery.data !== undefined && runtimeMode(healthQuery.data) === "fake";
  const pageScope = taskPageScope(
    [state, kind, search, liveSessionId, unrecovered, sequence, ...(usage ? [scope] : [])],
    filters,
    today,
    sort,
  );
  const pagination = useCursorPagination(pageKey, pageScope, tasksQuery);
  const { restoreHint, rememberRow } = useTaskPageRestore(
    restoring,
    pageKey,
    pageScope,
    pagination.page,
    tasksQuery,
  );
  // 旧 API 会忽略未知筛选参数。没有相应范围的统计回执时，不能把整页当作已筛选结果。
  const pages = tasksQuery.data?.pages;
  const unsupportedSort = sort !== "created" && pages?.some((page) => page.sort !== sort);
  const unsupportedUsage =
    usage &&
    pages?.some(
      (page) => page.prompt_usage !== usage.usage || page.prompt_version_id !== usage.version,
    );
  const unsupported =
    unsupportedUsage ||
    unsupportedSort ||
    (hasAdvanced && pages?.some((page) => !hasSummary(page.summary)));
  const counts = pages?.at(-1)?.summary;
  const matches = unsupported ? [] : cursorPageItems(pages ?? [], pagination.page);
  const sections = taskSections(matches, grouped);
  const groupIds = sections.flatMap(({ id }) => (id === null ? [] : [id]));
  const collapsePage = groupIds.some((id) => !collapsed.includes(id));
  const toggle = (ids: string[], collapse: boolean) => {
    setCollapsed((previous) => {
      const rest = previous.filter((id) => !ids.includes(id));
      return collapse ? [...rest, ...ids].slice(-100) : rest;
    });
  };
  const forbidden = isProblemError(tasksQuery.error) && tasksQuery.error.forbidden;
  const restoreAction = restore && (
    <Button
      size="compact"
      variant="ghost"
      className="text-accent pointer-coarse:min-h-11"
      onClick={restore}
    >
      恢复之前的筛选
    </Button>
  );
  const ordinaryFilters = Boolean(
    (state && !overview) || kind || query || unrecovered || hasAdvanced,
  );
  const extraFilters = ordinaryFilters || sequence !== null;
  const filtered = Boolean(usage || overview || liveSessionId || extraFilters);

  if (invalidScope)
    return (
      <section className="surface-panel" data-testid="tasks-page" aria-label="任务列表">
        <EmptyState
          title={
            invalidFilters
              ? "筛选条件无效，无法定位任务"
              : invalidOverview
                ? "任务来源无效，无法定位任务"
                : "直播或分片来源无效，无法定位任务"
          }
          action={
            <div className="flex flex-wrap justify-center gap-2">
              <Button size="compact" onClick={() => clearFilters("remove-scope")}>
                移除无效范围
              </Button>
              {restoreAction}
            </div>
          }
        />
      </section>
    );

  if (usage && !origin.title)
    return (
      <section className="surface-panel" data-testid="tasks-page">
        {origin.pending ? (
          <RowSkeletons label="正在核对提示词版本" layout="tasks" rows={3} />
        ) : (
          <>
            <ErrorState
              title="无法核验提示词版本"
              description="版本不可用或与来源模板不匹配，已停止查询任务。"
              onRetry={origin.retry}
              retrying={origin.fetching}
            />
            <div className="flex justify-center pb-4">
              <Button size="compact" onClick={removeUsage}>
                移除版本范围
              </Button>
            </div>
          </>
        )}
      </section>
    );
  return (
    <div className="@container space-y-3 [&>.page-header>p]:sr-only" data-testid="tasks-page">
      <PageHeader
        description="查看执行进度，关闭页面不影响后台任务"
        badge={
          fakeMode ? <Badge className="border-warning/35 text-warning">Fake 环境</Badge> : null
        }
      >
        {!forbidden && !overview && (!liveSessionId || picked) && (
          <TaskSessionPicker
            selected={liveSessionId}
            site={filters.platform}
            onPick={pickSession}
          />
        )}
        {!forbidden && (
          <TaskFilterViews
            current={{ state: viewState(state, unrecovered), kind, grouped }}
            filters={filters}
            overview={overview}
            pinnedPrompt={!!usage}
            sequence={
              liveSessionId && liveOrigin.isSuccess && liveOrigin.data.id === liveSessionId
                ? sequence
                : undefined
            }
            onApply={applyView}
          />
        )}
        {fakeMode ? (
          <Button
            variant="secondary"
            aria-label="新建模拟任务"
            title="新建模拟任务"
            className="@max-[22rem]:size-11 @max-[22rem]:p-0"
            onClick={() => setCreateOpen(true)}
          >
            <Plus aria-hidden="true" />
            <span className="@max-[22rem]:hidden">新建模拟任务</span>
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

      <section className="surface-panel relative overflow-clip" aria-label="任务列表">
        <RefreshLine active={tasksQuery.isRefetching} />
        <div className="flex flex-wrap items-center justify-between gap-x-2 px-2 [&:has(>section)]:pt-1 @sm:px-3">
          {!forbidden && !unsupported && query === serverQuery && hasSummary(counts) && (
            <TaskSummaryBar summary={counts} focus={focus} onChange={setFocus} />
          )}
          <div className="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-1 empty:hidden">
            {filtered &&
              !unsupported &&
              !forbidden &&
              pagination.controls.total != null &&
              query === serverQuery && (
                <span className="mr-1 text-xs tabular-nums text-secondary">
                  {extraFilters || usage ? "筛选结果" : overview ? "进行中共" : "本场共"}{" "}
                  {pagination.controls.total} 项
                </span>
              )}
            {matches.length > 0 && ordinaryFilters && (
              <Button
                size="compact"
                variant="ghost"
                className="px-1.5 text-accent"
                onClick={() => clearFilters("ordinary")}
              >
                清除筛选
              </Button>
            )}
          </div>
        </div>
        <div ref={measureToolbar} className="list-toolbar py-2 @max-[34rem]:px-2">
          <span className="sr-only" aria-live="polite" aria-busy={tasksQuery.isPending}>
            本页 {matches.length} 项
          </span>
          {usage && origin.title && (
            <UsageBar
              source={usage}
              title={origin.title}
              change={changeUsage}
              remove={removeUsage}
            />
          )}
          {overview && (
            <div
              role="region"
              aria-label="来自总览的进行中任务"
              className="mb-3 flex flex-wrap items-center gap-2 text-xs"
            >
              <Link
                to="/"
                className="inline-flex items-center gap-1 rounded-control px-2 py-1.5 font-medium text-accent hover:bg-accent-soft pointer-coarse:min-h-11"
              >
                <ArrowLeft aria-hidden className="size-3.5" />
                返回总览
              </Link>
              <TaskFilterChip
                label="进行中"
                hint="查看全部状态，保留任务类型和搜索内容"
                onRemove={() => clearFilters("remove-scope")}
              />
              {restoreAction}
            </div>
          )}
          {liveSessionId && (
            <div
              role="region"
              aria-label={picked ? "选定的直播场次" : "来自直播的本场筛选"}
              className="mb-3 flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2 rounded-lg border border-accent/20 bg-accent-soft px-3 py-2.5 text-xs"
            >
              <div className="flex min-w-0 flex-1 basis-64 items-start gap-2.5 @max-[25rem]:flex-col @max-[25rem]:gap-1">
                <span className="inline-flex h-5 shrink-0 items-center gap-1.5 font-medium text-accent">
                  <RadioTower aria-hidden className="size-3.5" />
                  {picked ? "已选直播" : "来自直播"}
                </span>
                <span
                  aria-hidden
                  className="mt-0.5 h-3.5 w-px shrink-0 bg-accent/20 @max-[25rem]:hidden"
                />
                <div className="min-w-0 max-w-full flex-1">
                  <LiveOriginInfo sessionId={liveSessionId} query={liveOrigin} />
                </div>
              </div>
              <span className="ml-auto flex min-w-0 max-w-full flex-wrap items-center justify-end gap-1 @max-[25rem]:ml-0 @max-[25rem]:justify-start">
                {unrecovered && (
                  <TaskFilterChip
                    label="未恢复失败"
                    hint="保留失败状态，包含历史失败"
                    danger
                    onRemove={removeUnrecovered}
                  />
                )}
                {sequence !== null && (
                  <TaskFilterChip
                    label={sliceLabel(sequence)}
                    hint="包括本场其他分片"
                    onRemove={removeSequence}
                  />
                )}
                <Link
                  className="inline-flex h-7 items-center gap-1 rounded-md px-2 font-medium text-accent pointer-coarse:min-h-11 transition-colors hover:bg-surface focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
                  to={"/live/" + liveSessionId}
                >
                  {picked ? (
                    <ArrowUpRight aria-hidden className="size-3.5" />
                  ) : (
                    <ArrowLeft aria-hidden className="size-3.5" />
                  )}
                  {picked ? "查看直播" : "返回直播"}
                </Link>
                <Button
                  size="compact"
                  variant="ghost"
                  className="h-7 gap-1 px-2 text-secondary"
                  title={
                    picked
                      ? "移除场次和分片，保留其他条件"
                      : "清除本场、分片、类型与状态，保留搜索内容"
                  }
                  onClick={() => (picked ? pickSession("") : clearFilters("remove-scope"))}
                >
                  <X aria-hidden className="size-3.5" />
                  清除本场
                </Button>
                {restoreAction}
              </span>
            </div>
          )}
          {hasAdvanced && (
            <div className="mb-2 flex flex-wrap gap-2">
              {taskChips(filters).map(({ label, hint, keys }) => (
                <TaskFilterChip
                  key={label}
                  label={label}
                  hint={hint}
                  onRemove={() => removeFilters(keys)}
                />
              ))}
            </div>
          )}
          <div className="grid grid-cols-2 items-center gap-2 @[40rem]:grid-cols-[auto_1fr_1fr] @[58rem]:flex @[58rem]:gap-3">
            <div className="col-span-full row-start-3 flex min-w-0 flex-wrap items-center justify-between gap-1 @[40rem]:col-span-1 @[40rem]:row-start-1">
              <SegmentedControl
                label="任务视图"
                className="bg-transparent px-0 [&>button]:aria-pressed:bg-accent-soft [&>button]:aria-pressed:shadow-none @max-[70rem]:[&_svg]:hidden @max-[25rem]:[&>button]:px-1.5"
                options={[
                  ["content", "按内容", Files],
                  [true, "按类型", Layers],
                  [false, "平铺", List],
                ]}
                value={grouped}
                onChange={setGrouped}
              />
              {!forbidden && groupIds.length > 0 && (
                <Button
                  size="compact"
                  variant="ghost"
                  className="px-1.5"
                  onClick={() => toggle(groupIds, collapsePage)}
                >
                  {collapsePage ? "收起本页" : "展开本页"}
                </Button>
              )}
              {!grouped && !forbidden && (
                <Select
                  aria-label="平铺排序"
                  className="h-8 w-24 truncate border-transparent bg-transparent pl-1.5 text-xs text-secondary hover:border-border pointer-coarse:h-11"
                  value={sort}
                  onChange={(event) => setSort(readTaskSort(event.target.value))}
                >
                  {Object.entries(taskSortLabels).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              )}
            </div>
            <div className="contents">
              {!overview && (
                <SegmentedControl
                  label="状态筛选"
                  className="col-span-full @[40rem]:col-span-2 @[40rem]:ml-auto @max-[26rem]:grid @max-[26rem]:w-full @max-[26rem]:grid-cols-5 @max-[26rem]:[&>button]:px-0 @max-[16rem]:grid-cols-3"
                  value={state === "PARTIAL_SUCCESS" ? state : stateGroup}
                  onChange={setStateFilter}
                  options={taskStateFilters.map((item) => [item.id, item.label] as const)}
                />
              )}
              {unrecovered && !liveSessionId && (
                <TaskFilterChip
                  label="未恢复失败"
                  hint="保留失败状态，包含历史失败"
                  danger
                  onRemove={removeUnrecovered}
                />
              )}
              {state === "PARTIAL_SUCCESS" && (
                <TaskFilterChip
                  label={taskStateLabels[state]}
                  hint="移除待核验条件，保留其他筛选"
                  onRemove={() => setStateFilter("")}
                />
              )}
              {exactState && stateGroup === "active" && (
                <TaskFilterChip
                  label={taskStateLabels[state as Task["state"]]}
                  hint="查看全部进行中任务"
                  onRemove={() => setStateFilter("active")}
                />
              )}
              <div className="min-w-0 @[58rem]:w-36 @[70rem]:w-44">
                <Select
                  aria-label="任务类型筛选"
                  className="w-full truncate pointer-coarse:h-11"
                  value={kind}
                  onChange={(event) => setKind(event.target.value)}
                >
                  <TaskKindOptions />
                </Select>
              </div>
            </div>
            <div className="relative min-w-0 @[40rem]:col-span-2 @[58rem]:w-48 @[70rem]:w-72 @max-[22rem]:[&_input:placeholder-shown]:pr-2">
              <SearchInput
                key={scope}
                label="搜索任务"
                placeholder="搜索任务"
                title="搜索任务、博主、直播标题或编号。同名标题或博主可加引号，如“已恢复”"
                value={search}
                onChange={setSearch}
                maxLength={advancedQuery.q ? 199 - advancedQuery.q.length : 200}
              />
            </div>
          </div>
        </div>
        {!grouped && !forbidden && sort !== "created" && !unsupported && (
          <p className="border-t border-border px-4 py-1.5 text-xs leading-5 text-secondary">
            {sort === "cost"
              ? "仅比较可核算的人民币费用，待结算、待对账和不可比项置后。"
              : sort === "duration"
                ? "只比较最近一次执行，未结束或耗时未知的任务置后。"
                : sort === "state"
                  ? "按状态分组排列，失败在前，包含已恢复的历史失败。"
                  : null}
            任务更新可能改变页内顺序或所在页。
          </p>
        )}
        {!unsupported && restoreHint && (
          <p role="status" className="px-4 py-2 text-xs text-secondary">
            {restoreHint}
          </p>
        )}
        {unsupported ? (
          <ErrorState
            title={unsupportedSort ? "无法核验当前排序" : "无法核验当前筛选"}
            description={
              unsupportedUsage
                ? "任务服务未确认提示词版本和用途，已隐藏结果。请更新服务后重试。"
                : unsupportedSort
                  ? "服务未确认排序方式。请重试或改为按创建时间排序。"
                  : "任务服务尚未返回范围统计。请重试或移除高级条件，其他范围保持不变。"
            }
            onRetry={() => void tasksQuery.refetch()}
            retrying={tasksQuery.isFetching}
          />
        ) : tasksQuery.isPending ? (
          <>
            <TaskColumns />
            <RowSkeletons
              label="正在加载任务"
              layout="tasks"
              rows={5}
              className="border-t border-border"
            />
          </>
        ) : tasksQuery.error && (!tasksQuery.data || forbidden) ? (
          forbidden ? (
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
            {!tasksQuery.isError && (
              <>
                <TaskArchiveSelection tasks={matches} />
                <TaskArchiveSelection tasks={matches} manual />
              </>
            )}
            {stateGroup === "failed" && (
              <p className="px-4 py-2 text-xs text-secondary">
                {unrecovered
                  ? "当前只列出尚未被后续成功覆盖的失败。"
                  : "失败列表包含历史失败。同一对象若已有后续成功，直播详情只统计尚未恢复的失败。"}
              </p>
            )}
            <div
              className="divide-y divide-border border-t border-border"
              onClickCapture={rememberRow}
            >
              <TaskRows
                sections={sections}
                collapsed={collapsed}
                toggle={toggle}
                liveSessionId={picked ? "" : liveSessionId}
              />
              {!matches.length && !filtered ? (
                <EmptyState
                  title="暂无任务记录"
                  description="创建任务后，可在这里查看执行进度和结果。"
                />
              ) : (
                !matches.length && (
                  <EmptyState
                    title={
                      usage && !extraFilters && !liveSessionId
                        ? usage.usage === "review"
                          ? "此版本暂无评测任务"
                          : "此版本暂无正式使用记录"
                        : query
                          ? "没有匹配的任务"
                          : "当前筛选下没有任务"
                    }
                    action={
                      <div className="flex flex-wrap justify-center gap-2">
                        {liveSessionId && sequence !== null && (
                          <Button
                            size="compact"
                            variant="primary"
                            onClick={() => clearFilters("whole-session")}
                          >
                            {usage ? "查看本场该版本任务" : "查看本场全部任务"}
                          </Button>
                        )}
                        {ordinaryFilters && (
                          <Button size="compact" onClick={() => clearFilters("ordinary")}>
                            清除筛选
                          </Button>
                        )}
                      </div>
                    }
                  />
                )
              )}
            </div>
            {search.trim() === serverQuery && <Pagination sticky {...pagination.controls} />}
          </>
        )}
      </section>
    </div>
  );
}

function TaskDetailPage({ taskId }: { taskId: string }) {
  const [detailParams] = useSearchParams();
  const taskQuery = useQuery({
    queryKey: queryKeys.task(taskId),
    queryFn: ({ signal }) => getTask(taskId, signal),
    refetchOnMount: "always",
  });
  // 标签标题也会缓存任务。每次进入详情先核对本次读取，再允许追踪执行、费用和业务结果。
  // 同次阅读中已核验的记录遇到临时刷新错误，仍保留原有刷新提示。
  const [verified, setVerified] = useState(false);
  const current = taskQuery.isSuccess && taskQuery.isFetchedAfterMount && !taskQuery.isFetching;
  const matches =
    taskQuery.data?.id === taskId ||
    (!!readSessionFilter(taskId) && taskQuery.data?.id === taskId.toLowerCase());
  useEffect(() => {
    if (current) setVerified(matches);
  }, [current, matches]);
  const task = (current || verified) && matches ? taskQuery.data : undefined;
  const source = taskQuery.isSuccess ? task : undefined;
  const contentId =
    source?.kind === "live.summary" && visibleSession(source)
      ? readSessionFilter(source.content_id)
      : "";
  const report = useQuery({
    queryKey: ["documents", contentId, "summary"],
    enabled: !!contentId,
    queryFn: ({ signal }) => getLiveSummary(contentId, signal),
    refetchOnMount: "always",
    retry: false,
  });
  const state: unknown = useLocation().state;
  const billReturn = useBillReturn(state, taskId);
  const [requestedCall, setRequestedCall] = useState(() => billingCall(state, taskId));
  const [openSlice, setOpenSlice] = useState(() => !requestedCall && reopenSlice(state, taskId));
  const [moreOpen, setMoreOpen] = useState(!!requestedCall || openSlice);
  const sliceTrigger = useRef<HTMLButtonElement>(null);
  const reviewReturn = useReviewReturn(detailParams, task);
  if (
    !task ||
    (isProblemError(taskQuery.error) &&
      (taskQuery.error.status === 404 || taskQuery.error.forbidden))
  ) {
    if (isProblemError(taskQuery.error) && taskQuery.error.status === 404) {
      return <DetailNotFound backTo="/tasks" />;
    }
    return (
      <div className="@container space-y-5">
        {taskQuery.isPending || taskQuery.isFetching ? (
          <DetailSkeleton layout="task" label="正在加载任务详情" />
        ) : (
          <ErrorState
            title="任务详情加载失败"
            description={
              current && !matches
                ? "返回的任务编号与当前记录不一致，请重新加载。"
                : problemText(taskQuery.error)
            }
            onRetry={() => void taskQuery.refetch()}
            retrying={taskQuery.isFetching}
          />
        )}
      </div>
    );
  }

  const session = visibleSession(task);
  const review = isPromptReviewKind(task.kind);
  const back = sliceReturn(state, task);
  const original = recoveryReturn(state, task);
  const liveTitle = task.context?.content_title || (task.content_id ? "关联内容名称未获取" : null);
  const heading = review ? taskKindTitle(task) : liveTitle || taskKindTitle(task);
  const creatorName = task.context?.creator_name;
  const reviewSource = review
    ? promptReviewSourceLabel(task.kind, task.context?.content_title, creatorName)
    : null;
  const liveTarget = taskLiveLink(
    task,
    contentId && report.isSuccess && !report.isFetching ? report.data : null,
  );
  const returnSession =
    detailParams.size === 2 && detailParams.get("from") === "live"
      ? readSessionFilter(detailParams.get("live_session_id"))
      : null;
  return (
    <Dialog
      open={moreOpen}
      onOpenChange={(open) => {
        if (!open) {
          setRequestedCall(null);
          setOpenSlice(false);
        }
        setMoreOpen(open);
      }}
    >
      <div
        className="@container relative space-y-3 [&_h1]:@max-[20rem]:text-base"
        data-testid="task-detail-page"
      >
        <DetailPageHeader
          actions={
            <>
              {billReturn && (
                <Button asChild size="compact" variant="secondary">
                  <Link to={billReturn.path} state={billReturn.state}>
                    <ArrowLeft aria-hidden />
                    返回账单
                  </Link>
                </Button>
              )}
              {reviewReturn && !reviewReturn.unavailable && (
                <Button asChild size="compact" variant="secondary">
                  <Link to={reviewReturn.path}>
                    <ArrowLeft aria-hidden />
                    返回评测历史
                  </Link>
                </Button>
              )}
              {returnSession && returnSession === session && (
                <Button asChild size="compact" variant="secondary">
                  <Link to={`/live/${returnSession}`}>
                    <ArrowLeft aria-hidden />
                    返回直播
                  </Link>
                </Button>
              )}
              {!review && liveTarget && session && (
                <Button asChild size="compact" variant="primary">
                  <Link to={`/live/${session}`} state={liveTarget.state}>
                    {task.kind === "live.summary" ? (
                      <FileText aria-hidden />
                    ) : (
                      <SquarePlay aria-hidden />
                    )}
                    {liveTarget.label}
                  </Link>
                </Button>
              )}
              {original && (
                <Button asChild size="compact" variant="secondary">
                  <Link to={original}>
                    <ArrowLeft aria-hidden />
                    返回原任务
                  </Link>
                </Button>
              )}
              {back && (
                <Button asChild size="compact" variant="secondary">
                  <Link to={back.to} state={{ openSlice: back.source }}>
                    <ArrowLeft aria-hidden />
                    返回分片 #{back.sequence}
                  </Link>
                </Button>
              )}
              {canTraceSlice(task) && (
                <Button
                  ref={sliceTrigger}
                  size="compact"
                  variant="secondary"
                  aria-haspopup="dialog"
                  onClick={() => {
                    setOpenSlice(true);
                    setMoreOpen(true);
                  }}
                >
                  同片追溯
                </Button>
              )}
              <TaskMoreDetailsButton />
            </>
          }
          title={
            session && returnSession !== session && !review && !liveTarget ? (
              <Link
                className="group/live inline-flex max-w-full items-center gap-1.5 rounded-sm text-accent underline decoration-accent/40 decoration-1 underline-offset-4 transition-colors hover:text-accent-hover hover:decoration-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                to={`/live/${session}`}
                title="打开对应直播详情"
              >
                <span className="truncate">{heading}</span>
                <ArrowUpRight
                  aria-hidden
                  className="size-[1.05em] shrink-0 transition-transform group-hover/live:-translate-y-0.5 group-hover/live:translate-x-0.5"
                />
              </Link>
            ) : (
              heading
            )
          }
          avatar={
            <TaskIcon kind={task.kind} stage={task.stage} platform={task.context?.platform} large />
          }
          showAvatarOnMobile
          status={
            <>
              <TaskCenterBadge task={task} />
              <TaskIdentifier id={task.id} />
              {task.context?.simulated === true && (
                <Badge className="border-warning/35 text-warning">模拟结果</Badge>
              )}
            </>
          }
        >
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            {reviewReturn?.unavailable && (
              <span role="status" className="text-warning">
                原评测记录或版本暂不可用，已保留任务详情。
              </span>
            )}
            {review && task.context?.review_detail && (
              <span className="truncate text-secondary">
                {task.context.review_detail.mode === "provider" ? "真实模型评测" : "离线回放评测"}
              </span>
            )}
            {reviewSource && (
              <span className="min-w-0 truncate" title={reviewSource}>
                {reviewSource}
              </span>
            )}
            {!review && creatorName && (
              <span className="truncate" title={creatorName}>
                {creatorName}
              </span>
            )}
            {!review && liveTitle && (
              <span className="truncate" title={task.kind}>
                {taskKindTitle(task)}
              </span>
            )}
            {!review && task.context?.scope && (
              <span className="min-w-0 tabular-nums">{taskScopeLabel(task)}</span>
            )}
            {review && session && task.context?.content_title && (
              <Link
                className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
                to={`/live/${session}`}
                title="查看评测使用的样本直播"
              >
                查看样本直播
                <ArrowUpRight aria-hidden className="size-3.5" />
              </Link>
            )}
          </div>
        </DetailPageHeader>
        <RefreshWarning query={taskQuery} label="任务详情" />
        <div className="relative">
          <RefreshLine active={taskQuery.isRefetching} />
          <TaskPanels
            task={task}
            openSlice={openSlice}
            openDetails={() => setMoreOpen(true)}
            restoreSliceFocus={() => sliceTrigger.current?.focus()}
            requestedCall={task.id === taskId ? requestedCall : null}
          />
        </div>
      </div>
    </Dialog>
  );
}
