import { billingCheckAdvice, executionCheckAdvice } from "./taskGuidance";
import { useEffect, useLayoutEffect, useRef } from "react";
import {
  queryOptions,
  skipToken,
  useIsMutating,
  useQueries,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  ArrowRight,
  Bell,
  CircleCheck,
  FileText,
  Inbox,
  Mail,
  MailOpen,
  RefreshCw,
  TriangleAlert,
} from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";

import { isProblemError } from "../api/client";
import {
  getNotification,
  listNotifications,
  markNotificationsRead,
  NoticeReadError,
  type NoticeBatchRequest,
  type ReadCommand,
  toggleNotificationRead,
  type Notice,
  type NoticeFilter,
} from "../api/notifications";
import { noticeWaitCondition } from "./taskPresentation";
import { queryKeys } from "../api/queryKeys";
import { RowSkeletons } from "../components/Loading";
import { PageHeader } from "../components/PageHeader";
import { Pagination } from "../components/Pagination";
import { PanelHeader } from "../components/PanelHeader";
import { ReadFailure } from "../components/ReadFailure";
import { usePlatformAuthPanel } from "../components/platformAuthContext";
import { EmptyState } from "../components/states";
import { StatusBadge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { RefreshLine } from "../components/ui/skeleton";
import { useNotificationHealth } from "../lib/useNotificationHealth";
import { cursorPageItems, useCursorPagination } from "../lib/usePagination";
import { cn, formatBeijingTime, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";

import { NotificationReadActions, NotificationReadChoice } from "./NotificationReadActions";
import { useNotificationSelection } from "./useNotificationSelection";

const filters = [
  ["all", "全部"],
  ["unread", "未读"],
  ["active", "未解除"],
  ["resolved", "已解除"],
] as const satisfies readonly (readonly [NoticeFilter, string])[];

const severity = { warning: "提醒", critical: "紧急", info: "提示" };
const targetNames = {
  auth: "平台授权",
  monitors: "直播监控",
  live: "直播场次",
  task: "任务",
  billing: "用量与费用",
  system: "系统巡检",
};
const pageSize = 10;

function isEditorial(item: Notice) {
  return item.target === "live" && item.reason.startsWith("EDITORIAL_");
}

function validId(id?: string | null) {
  return id && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(id) ? id : null;
}

// 列表与详情只接受契约内的对象及固定路由。标题、正文和解除依据一律作为纯文本。
function sourceLink(item: Notice) {
  const id = validId(item.object_id);
  switch (item.target) {
    case "monitors":
      if (item.object_id === null) return { to: "/live?monitor=all", label: "查看全部监控" };
      if (!id) return "无法定位该监控账号";
      return { to: "/live?monitor=" + id, label: "直播监控" };
    case "billing": {
      const reservation = validId(item.reservation_id);
      if (reservation)
        return { to: "/settings/billing?reservation=" + reservation, label: "查看该笔预留" };
      // 仅旧通知没有预留编号时可按任务核对；损坏的预留不能扩大到整项任务。
      if (item.reservation_id == null && id)
        return { to: "/settings/billing?task=" + id, label: "查看该任务费用" };
      return "没有可定位的预留或任务编号";
    }
    case "live":
    case "task": {
      if (!id) return "来源已删除或无权查看";
      if (item.target === "task") return { to: `/tasks/${id}`, label: "任务详情" };
      const to = `/live/${id}`;
      if (isEditorial(item)) {
        const livePanel =
          item.reason === "EDITORIAL_TIMELINE"
            ? "时间轴"
            : item.reason === "EDITORIAL_SUMMARY"
              ? "总结"
              : undefined;
        return { to, state: { noticeSession: id, livePanel }, label: "查看场次正文" };
      }
      const recording =
        item.reason.startsWith("RECORDING_") || item.reason === "PIPELINE_AUDIO_INPUT_FAILED";
      return {
        to,
        state: { noticeSession: id, noticePanel: recording ? "recording" : "processing" },
        label: recording ? "录制诊断" : "AI 处理进度",
      };
    }
    default:
      return null;
  }
}

function NoticeSource({ item, inDialog = false }: { item: Notice; inDialog?: boolean }) {
  const { setPanel } = usePlatformAuthPanel();
  const link = sourceLink(item);
  if (typeof link === "string") return <span className="text-xs text-muted">{link}</span>;
  const variant = inDialog ? "primary" : "secondary";
  const action = link ? (
    <Button asChild size="compact" variant={variant}>
      <Link to={link.to} state={link.state}>
        {link.label}
        <ArrowRight aria-hidden />
      </Link>
    </Button>
  ) : item.target === "auth" ? (
    <Button size="compact" variant={variant} onClick={() => setPanel(item.platform ?? "all")}>
      平台授权
      <ArrowRight aria-hidden />
    </Button>
  ) : null;
  return inDialog && action ? <DialogClose asChild>{action}</DialogClose> : action;
}

function NoticeStatus({ item }: { item: Notice }) {
  const resolved = !!item.resolved_at;
  const urgent = !resolved && item.severity === "critical";
  const source = item.platform === "bilibili" ? "B 站" : item.platform === "douyin" ? "抖音" : null;
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-secondary">
      <StatusBadge
        tone={
          resolved ? "success" : urgent ? "danger" : item.severity === "info" ? "accent" : "warning"
        }
      >
        {resolved ? "已解除" : "未解除"}
      </StatusBadge>
      <span className={cn("inline-flex items-center gap-1", urgent && "font-medium text-danger")}>
        {urgent && <TriangleAlert aria-hidden className="size-3.5" />}
        {severity[item.severity]}
      </span>
      <span>{[source, targetNames[item.target]].filter(Boolean).join(" · ")}</span>
      {!item.read_at && <span className="font-medium text-accent">未读</span>}
    </div>
  );
}

function Evidence({ item }: { item: Notice }) {
  // 通知是上次巡检的记录，不能代替当前交付状态或据此解除原异常。
  const condition = item.target === "task" && !item.resolved_at && noticeWaitCondition(item.reason);
  return (
    <>
      {condition && <p className="text-xs text-secondary">提醒时 · {condition}</p>}
      <p className="text-sm leading-6 whitespace-pre-wrap wrap-anywhere text-secondary">
        {item.body}
      </p>
      {!item.resolved_at &&
        (item.target === "billing" ||
          (item.target === "task" && item.reason === "PIPELINE_TASK_STALLED")) && (
          <p className="text-xs text-warning">
            {item.target === "billing" ? billingCheckAdvice : executionCheckAdvice}
          </p>
        )}
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs leading-5 tabular-nums text-muted">
        <span>首次 {formatBeijingTime(item.created_at)}</span>
        <span>最近 {formatBeijingTime(item.last_seen_at)}</span>
        <span>共 {item.occurrences} 次</span>
      </div>
      {item.resolved_at && (
        <p className="flex items-start gap-1.5 text-xs leading-5 text-secondary">
          <CircleCheck className="mt-0.5 size-4 shrink-0 text-success" aria-hidden />
          <span className="wrap-anywhere">
            {formatBeijingTime(item.resolved_at)} 解除{item.resolution && ` · ${item.resolution}`}
          </span>
        </p>
      )}
    </>
  );
}

function readError(error: unknown) {
  if (!isProblemError(error)) return undefined;
  if (error.forbidden) return "无权查看通知，请确认当前登录状态。";
  if (error.status === 404) return "通知已不存在，请刷新列表。";
}

const issueLimit = 20;

function matchesSource(summary: Notice, item: Notice) {
  return (
    item.revision >= summary.revision &&
    item.target === summary.target &&
    item.reason === summary.reason &&
    item.object_id === summary.object_id &&
    item.platform === summary.platform &&
    item.reservation_id === summary.reservation_id
  );
}

function QualityIssues({ item }: { item: Notice }) {
  const issues = item.quality_issues?.slice(0, issueLimit);
  if (!issues?.length) return <p className="text-sm text-muted">暂无可查看的问题原文。</p>;
  return (
    <section aria-label="问题原文" className="border-t border-border pt-3">
      <h4 className="text-sm font-semibold">问题原文</h4>
      {issues.length === issueLimit && (
        <p className="mt-1 text-xs text-muted">详情最多展示前 {issueLimit} 处。</p>
      )}
      <ol className="divide-y divide-border text-sm leading-6 wrap-anywhere">
        {issues.map((issue, index) => (
          <li key={`${index}-${issue.location}`} className="space-y-1.5 py-3 last:pb-0">
            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <span className="font-medium">{issue.location}</span>
              <span className="text-xs text-secondary">{issue.reasons.join(" · ")}</span>
            </div>
            <blockquote className="border-l-2 border-border pl-3 whitespace-pre-wrap">
              {issue.heading && <p className="font-medium">{issue.heading}</p>}
              {issue.text && <p>{issue.text}</p>}
            </blockquote>
          </li>
        ))}
      </ol>
    </section>
  );
}

// 各筛选和分页共享详情核验结论。仅存当前会话中的阻断标记，禁止回填通知正文。
type SourceBlock = { revision: number; denied: boolean } | null;
const blockKey = (id: string) => [...queryKeys.notifications, "source-block", id] as const;

function NoticeDetail({
  summary,
  listError,
  previouslyDenied,
}: {
  summary: Notice;
  listError: boolean;
  previouslyDenied: boolean;
}) {
  const client = useQueryClient();
  const editorial = isEditorial(summary);
  const showIssues = canViewIssues(summary, listError);
  const detail = useQuery({
    queryKey: [...queryKeys.notifications, "detail", summary.id, summary.revision, showIssues],
    queryFn: ({ signal }) => getNotification(summary.id, signal),
    gcTime: 0,
    refetchOnMount: "always",
    // 正常轮询保留当前阅读位置。收到通知变更事件时立即失效，重新核验前撤下原文。
    ...(showIssues && {
      staleTime: 60000,
      refetchOnWindowFocus: "always",
      refetchOnReconnect: "always",
      refetchInterval: 30000,
    }),
    retry: false,
  });
  const denied =
    isProblemError(detail.error) &&
    (detail.error.unauthenticated || detail.error.forbidden || detail.error.status === 404);
  const matched = detail.isSuccess && matchesSource(summary, detail.data);
  const checked = detail.isFetchedAfterMount && !detail.isPaused && !detail.isFetching;
  useEffect(() => {
    // 临时网络错误不能恢复此前已失效的入口。只有本次详情重新匹配后才恢复。
    if (!checked || (!denied && !detail.isSuccess)) return;
    client.setQueryData<SourceBlock>(blockKey(summary.id), (previous) => {
      if (previous && previous.revision > summary.revision) return previous;
      if (matched) return previous ? null : undefined;
      return { revision: summary.revision, denied };
    });
  }, [client, checked, denied, detail.isSuccess, matched, summary.id, summary.revision]);
  // 原文仅取本次成功的详情。列表更新、来源隐藏或解除时，不沿用此前的原文。
  const item =
    denied ||
    (previouslyDenied && !checked) ||
    ((editorial || previouslyDenied) && (!detail.isFetchedAfterMount || detail.isError))
      ? undefined
      : detail.data;
  const verified = item && !listError && detail.isFetchedAfterMount && !detail.isPaused && matched;
  return (
    <>
      <DialogHeader>
        <RefreshLine active={detail.isRefetching} />
        <DialogTitle icon={Bell}>通知详情</DialogTitle>
      </DialogHeader>
      <DialogBody>
        {!item && !detail.isError && <RowSkeletons label="正在读取通知详情" />}
        {detail.isError && (
          <ReadFailure
            name="通知详情"
            message={readError(detail.error)}
            stale={detail.isRefetchError && !!item}
            retrying={detail.isFetching}
            retry={() => void detail.refetch()}
          />
        )}
        {item && (
          <div className="space-y-3">
            <NoticeStatus item={item} />
            <h3 className="text-sm font-semibold wrap-anywhere">{item.title}</h3>
            <Evidence item={item} />
            {item.read_at && (
              <p className="text-xs text-muted">已读于 {formatBeijingTime(item.read_at)}</p>
            )}
            {verified && showIssues && !detail.isStale && !item.resolved_at && (
              <QualityIssues item={item} />
            )}
          </div>
        )}
      </DialogBody>
      {verified && item.target !== "system" && !detail.isFetching && (
        <DialogFooter>
          <NoticeSource item={item} inDialog />
        </DialogFooter>
      )}
    </>
  );
}

function canViewIssues(item: Notice, listError: boolean) {
  return isEditorial(item) && !!validId(item.object_id) && !item.resolved_at && !listError;
}

const readMutationKey = [...queryKeys.notifications, "read"];

function useNoticeWrite<T, R>(
  mutationFn: (value: T) => Promise<R>,
  networkMode: "online" | "always",
) {
  const client = useQueryClient();
  const { isCurrentSession } = useSession();
  const mutation = useMutation({
    mutationKey: readMutationKey,
    mutationFn,
    retry: false,
    networkMode,
    onSettled: async () => {
      if (!isCurrentSession()) return;
      // 成功、冲突和回执不明都重查服务端。未读数、分页和未解除数不能从本地扣减。
      await Promise.all([
        client.invalidateQueries({ queryKey: queryKeys.notifications }),
        client.invalidateQueries({ queryKey: queryKeys.snapshot }),
      ]);
    },
  });
  const submit = (value: T) => {
    // 按钮禁用要等下一次渲染。连续激活时直接查当前写入，阻止发出第二次请求。
    if (!client.isMutating({ mutationKey: readMutationKey })) mutation.mutate(value);
  };
  return { mutation, submit };
}

function NoticeRow({
  item,
  listError,
  block,
  disabled,
  checked,
  toggle,
}: {
  item: Notice;
  listError: boolean;
  block: SourceBlock | undefined;
  disabled: boolean;
  checked: boolean;
  toggle: () => void;
}) {
  const { csrfToken } = useSession();
  const denied = block?.denied;
  const { mutation, submit } = useNoticeWrite(
    (current: Notice) => toggleNotificationRead(current, csrfToken),
    "online",
  );
  const showIssues = !block && canViewIssues(item, listError);
  return (
    <article className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-center gap-y-2 pr-4 pl-1 py-3 @3xl:grid-cols-[auto_minmax(0,1fr)_auto]">
      {denied ? (
        <span />
      ) : (
        <NotificationReadChoice
          title={item.title}
          checked={checked}
          disabled={disabled || !!item.read_at}
          onChange={toggle}
        />
      )}
      <div className="min-w-0 space-y-1.5">
        {!denied && <NoticeStatus item={item} />}
        <Dialog>
          <h3 className="text-sm">
            <DialogTrigger
              title="查看通知详情"
              className={cn(
                "text-left wrap-anywhere hover:text-accent hover:underline",
                item.read_at ? "font-medium" : "font-semibold",
              )}
            >
              <span>{denied ? "重新核验通知" : item.title}</span>
              {showIssues && (
                <span className="ml-2 inline-flex items-center gap-1 align-middle text-xs font-medium text-accent">
                  <FileText aria-hidden className="size-3.5" />
                  查看问题原文
                </span>
              )}
            </DialogTrigger>
          </h3>
          <DialogContent variant={isEditorial(item) ? "large" : "form"}>
            <NoticeDetail summary={item} listError={listError} previouslyDenied={!!denied} />
          </DialogContent>
        </Dialog>
        {denied ? (
          <p className="text-xs text-muted">通知已不存在或无权查看。</p>
        ) : (
          <Evidence item={item} />
        )}
      </div>
      {!denied && (
        <div className="col-start-2 flex min-w-0 flex-wrap items-center justify-between gap-x-2 gap-y-1 @3xl:col-start-3 @3xl:ml-5 @3xl:justify-end">
          {block ? (
            <span className="text-xs text-muted">来源已变化，请重新查看详情。</span>
          ) : (
            <NoticeSource item={item} />
          )}
          <Button
            size="compact"
            variant="ghost"
            title={item.read_at ? "恢复未读提醒" : "标为已读不会解除异常"}
            loading={mutation.isPending}
            disabled={disabled}
            onClick={() => submit(item)}
          >
            {item.read_at ? <Mail aria-hidden /> : <MailOpen aria-hidden />}
            {item.read_at ? "标为未读" : "标为已读"}
          </Button>
        </div>
      )}
      {!denied && mutation.isError && (
        <p role="alert" className="col-span-full text-xs text-danger">
          {isProblemError(mutation.error) && mutation.error.preconditionFailed
            ? "通知已发生变化，请核对最新状态后重试。"
            : isProblemError(mutation.error) && mutation.error.forbidden
              ? "无权更改通知状态，请检查当前登录状态。"
              : "未能确认通知状态，请刷新后重试。"}
        </p>
      )}
    </article>
  );
}

export default function NotificationsPage() {
  const [params, setParams] = useSearchParams();
  const range =
    params.size === 0
      ? filters[0]
      : params.size === 1 && filters.find(([key]) => key === params.get("filter"));
  if (!range)
    return (
      <div className="space-y-5">
        <PageHeader />
        <EmptyState
          title="通知筛选范围无效"
          description="请重新选择通知范围。"
          action={<Button onClick={() => setParams({}, { replace: true })}>查看全部通知</Button>}
        />
      </div>
    );
  return <NotificationList range={range} />;
}

function NotificationList({ range: [filter, scopeLabel] }: { range: (typeof filters)[number] }) {
  const [, setParams] = useSearchParams();
  const { query: health, state, stats, lastCheck } = useNotificationHealth();
  const list = useInfiniteQuery({
    queryKey: [...queryKeys.notifications, "list", filter],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listNotifications(filter, pageParam, pageSize, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    refetchInterval: 30000,
    retry: false,
  });
  const pagination = useCursorPagination("notifications.page", filter, list, pageSize);
  const rows = cursorPageItems(list.data?.pages ?? [], pagination.page);
  const client = useQueryClient();
  function selectFilter(next: NoticeFilter) {
    setParams(next === "all" ? {} : { filter: next }, { replace: true });
  }
  // 计数来自全站巡检，不受当前分页限制。过期时保留上次数据，不据此建议处理对象。
  const otherRecords =
    state === "attention" && filter === "unread" && stats?.active
      ? ({ filter: "active", label: "查看未解除异常", hint: "标为已读不会解除异常。" } as const)
      : state === "ok" && filter === "active" && stats?.unread
        ? ({
            filter: "unread",
            label: "查看未读通知",
            hint: "异常解除后，未读记录仍会保留。",
          } as const)
        : null;
  return (
    <div className="@container min-w-0 space-y-5">
      <PageHeader />
      <section aria-label="站内通知" className="surface-panel relative min-w-0 overflow-clip">
        <RefreshLine active={list.isRefetching} />
        <PanelHeader
          title="通知记录"
          icon={Inbox}
          summary={
            list.data && (
              <span className="text-xs tabular-nums text-secondary">
                {filter === "all" ? "共" : "筛选结果"} {pagination.controls.total} 条
              </span>
            )
          }
          filterLabel="筛选通知"
          options={filters}
          value={filter}
          onChange={selectFilter}
          tools={
            <Button
              size="compact"
              loading={list.isFetching || health.isFetching}
              onClick={() => void client.invalidateQueries({ queryKey: queryKeys.notifications })}
            >
              <RefreshCw aria-hidden />
              刷新
            </Button>
          }
        />
        <div
          role="status"
          className="flex flex-wrap gap-x-4 gap-y-1 border-b border-border bg-surface-muted/50 px-4 py-2.5 text-xs tabular-nums text-secondary"
        >
          {state === "unknown" && (
            <span className="inline-flex items-center gap-1 font-medium text-warning">
              <TriangleAlert aria-hidden className="size-3.5" />
              业务状态未知
            </span>
          )}
          {stats && (
            <>
              <span className="inline-flex flex-wrap items-center gap-x-1">
                <span className={cn(stats.active > 0 && "font-medium text-ink")}>
                  {stats.active} 条未解除
                </span>
                {stats.critical > 0 && (
                  <span className="font-medium text-danger">其中 {stats.critical} 条紧急</span>
                )}
              </span>
              <span>{stats.unread} 条未读</span>
            </>
          )}
          <span className="sm:ml-auto">{lastCheck}</span>
        </div>
        {health.isError && (
          <div className="px-4 py-3">
            <ReadFailure
              name="业务巡检"
              stale={!!stats}
              retrying={health.isFetching}
              retry={() => void health.refetch()}
            />
          </div>
        )}
        {list.isPending && <RowSkeletons label="正在读取通知" />}
        {list.isError && !list.isFetchNextPageError && (
          <div className="px-4 py-3">
            <ReadFailure
              name="通知列表"
              message={readError(list.error)}
              stale={list.isRefetchError}
              retrying={list.isFetching}
              retry={() => void list.refetch()}
            />
          </div>
        )}
        {list.data && (
          <NoticeRecords
            key={filter}
            filter={filter}
            scopeLabel={scopeLabel}
            rows={rows}
            page={pagination.page}
            listError={list.isRefetchError}
            unavailable={list.isRefetchError || list.isPaused}
          />
        )}
        {list.isSuccess && rows.length === 0 && (
          <EmptyState
            title={filter === "all" ? "暂无通知记录" : "没有符合筛选条件的通知"}
            description={state === "unknown" ? "巡检状态待确认，请稍后刷新。" : otherRecords?.hint}
            action={
              filter !== "all" ? (
                <div className="flex flex-wrap justify-center gap-2">
                  {otherRecords && (
                    <Button
                      size="compact"
                      variant="primary"
                      onClick={() => selectFilter(otherRecords.filter)}
                    >
                      {otherRecords.label}
                    </Button>
                  )}
                  <Button size="compact" onClick={() => selectFilter("all")}>
                    查看全部通知
                  </Button>
                </div>
              ) : null
            }
          />
        )}
        <Pagination sticky {...pagination.controls} />
      </section>
    </div>
  );
}

function NoticeRecords({
  rows,
  filter,
  scopeLabel,
  page,
  listError,
  unavailable,
}: {
  rows: Notice[];
  filter: NoticeFilter;
  scopeLabel: string;
  page: number;
  listError: boolean;
  unavailable: boolean;
}) {
  const { csrfToken, isCurrentSession } = useSession();
  const blocks = useQueries({
    queries: rows.map((item) =>
      queryOptions<SourceBlock>({
        queryKey: blockKey(item.id),
        queryFn: skipToken,
      }),
    ),
  });
  const visible = rows.filter((_, index) => !blocks[index]?.data?.denied);
  const selection = useNotificationSelection(`${filter}:${page}`, visible);
  const busy = useIsMutating({ mutationKey: readMutationKey }) > 0;
  const canWrite = !!csrfToken && !unavailable;
  const matches = (request: NoticeBatchRequest) =>
    canWrite &&
    request.filter === filter &&
    (request.mode === "all"
      ? visible.length === rows.length && !selection.selected.length
      : request.items.length === selection.selected.length &&
        request.items.every(({ id, revision }) =>
          selection.selected.some((row) => row.id === id && row.revision === revision),
        ));
  const latest = useRef(matches);
  useLayoutEffect(() => {
    latest.current = matches;
    return () => {
      latest.current = () => false;
    };
  });

  const group = useRef<HTMLDivElement>(null);
  const { mutation, submit } = useNoticeWrite(
    (command: ReadCommand) =>
      markNotificationsRead(
        command,
        csrfToken,
        // 全部已读首次只冻结。只有用户核对范围和数量后才能提交原批次。
        () =>
          (command.request.mode !== "all" || command.step === "resume") &&
          latest.current(command.request),
        isCurrentSession,
      ),
    "always",
  );
  const { data, variables, isPending, isError, error } = mutation;
  const problem = error instanceof NoticeReadError ? error.cause : error;
  const original = error instanceof NoticeReadError ? error.command : variables;
  // 幂等键冲突时，查询到的可能是另一组同数量的选择，不能拿它继续提交。
  const conflict = isProblemError(problem) && problem.conflict;
  const prepared = data?.status === "prepared";
  const allBatch =
    isPending && variables.request.mode === "all" && variables.step === "start"
      ? "preparing"
      : prepared && data.mode === "all"
        ? data
        : undefined;
  const confirmAll: ReadCommand | undefined =
    !busy && prepared && data.mode === "all" && variables && matches(variables.request)
      ? { ...variables, step: "resume", frozen: data }
      : undefined;
  const locked = busy || isPending || prepared || isError;
  const start = (request: NoticeBatchRequest) => {
    if (!locked && matches(request)) submit({ key: newIdempotencyKey(), request, step: "start" });
  };
  return (
    <>
      <NotificationReadActions
        group={group}
        scopeLabel={scopeLabel}
        selected={selection.selected.length}
        available={selection.available}
        disabled={!canWrite || locked}
        disableAll={visible.length !== rows.length}
        selectPage={selection.selectPage}
        clear={selection.clear}
        readSelected={() =>
          start({
            mode: "selected",
            filter,
            items: selection.selected.map(({ id, revision }) => ({ id, revision })),
          })
        }
        all={{
          batch: allBatch,
          start: () => start({ mode: "all", filter }),
          cancel: mutation.reset,
          canConfirm: !!confirmAll,
          confirm: () => {
            if (confirmAll) submit(confirmAll);
          },
        }}
      />
      {isPending && !allBatch && (
        <p role="status" className="px-4 py-2 text-sm text-secondary">
          {variables.step === "check" ? "正在核实已读结果…" : "正在处理已读通知…"}
        </p>
      )}
      {((prepared && !allBatch) || isError) && variables && (
        <div
          role="alert"
          className="flex flex-wrap items-center gap-2 px-4 py-2 text-sm text-warning"
        >
          <span>
            {prepared
              ? matches(variables.request)
                ? `已固定「${scopeLabel}」范围内的 ${data.total} 条通知，尚未确认已读。继续只处理原批次。`
                : "可操作的通知已变化。请关闭本次操作，核对后重新选择。"
              : isProblemError(problem) && problem.forbidden
                ? "无权更改通知状态，请检查当前登录状态。"
                : conflict
                  ? "本次已读批次已过期或范围不符。请关闭后重新核对通知。"
                  : "未能确认本次已读结果。请先核实，系统不会自动重发。"}
          </span>
          {prepared && matches(variables.request) && (
            <Button
              size="compact"
              disabled={busy}
              onClick={() => {
                group.current?.focus();
                submit({ ...variables, step: "resume", frozen: data });
              }}
            >
              继续本次已读
            </Button>
          )}
          {isError && original && !conflict && (
            <Button
              size="compact"
              disabled={busy}
              onClick={() => {
                group.current?.focus();
                submit({ ...original, step: "check" });
              }}
            >
              核实结果
            </Button>
          )}
          <Button
            size="compact"
            variant="ghost"
            onClick={() => {
              group.current?.focus();
              mutation.reset();
            }}
          >
            关闭本次操作
          </Button>
        </div>
      )}
      {data?.status === "applied" && (
        <div role="status" className="px-4 py-2 text-sm text-secondary">
          本次标为已读 {data.updated} 条，原已读 {data.already_read} 条，未处理{" "}
          {data.skipped_ids.length} 条。
          {data.skipped_ids.length > 0 && (
            <details className="mt-1 text-warning">
              <summary className="cursor-pointer">查看未处理项</summary>
              <p>通知已变化或不可见，请核对最新状态后重新选择。</p>
              <ul className="list-inside list-disc wrap-anywhere">
                {data.skipped_ids.map((id) => (
                  <li key={id}>
                    {visible.find((item) => item.id === id)?.title ?? `通知编号 ${id}`}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
      <div className="divide-y divide-border">
        {rows.map((item, index) => (
          <NoticeRow
            key={item.id}
            item={item}
            listError={listError}
            block={blocks[index]?.data}
            disabled={!canWrite || locked}
            checked={selection.selected.includes(item)}
            toggle={() => selection.toggle(item)}
          />
        ))}
      </div>
    </>
  );
}
