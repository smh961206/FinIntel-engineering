import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ChevronDown, CircleAlert, CircleCheck, ListChecks } from "lucide-react";
import { Link } from "react-router-dom";
import { api, isProblemError, type ApiSchemas } from "../../api/client";
import { queryKeys } from "../../api/queryKeys";
import { taskStateLabels } from "../../components/taskStatus";
import { StatusBadge, type StatusTone } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Spinner } from "../../components/ui/skeleton";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../../components/ui/dialog";
import { cn, formatBeijingTime, newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";
import type { Task } from "../../api/tasks";
import { liveTaskHref, taskReasonLabel, taskTitle } from "../taskPresentation";
import { MediaCoverage } from "./MediaCoverage";
import { liveDelay } from "./sessionPresentation";
import { sessionTasksHref } from "./sessionTasks";
import { offset } from "./playbackTime";

type Stage = ApiSchemas["LiveStageHealth"];
type Issue = ApiSchemas["LiveStageIssue"];
type Progress = NonNullable<ApiSchemas["LiveSession"]["analysis_progress"]>;

const stageOrder = [
  "live_segment.asr",
  "live_segment.correct",
  "transcript.reading_layout",
  "live.topics",
  "live.summary",
] as const;

const issuePreviewLimit = 3;

function stageRank(kind: string) {
  const index = (stageOrder as readonly string[]).indexOf(kind);
  return index < 0 ? stageOrder.length : index;
}

function stageName(row: Stage) {
  const title = taskTitle(row.kind);
  return title === row.kind ? row.stage || row.kind : title;
}

function knownState(state: string): state is Task["state"] {
  return Object.hasOwn(taskStateLabels, state);
}

function summaryBusy(progress: Progress | null | undefined) {
  return progress?.summary_state === "WAITING" || progress?.summary_state === "PROCESSING";
}

function sessionTasksActive(session: ApiSchemas["LiveSession"]) {
  return (
    !!session.stage_health?.some((row) => row.pending + row.running + row.reconciling > 0) ||
    !!session.task_groups?.some(
      (group) => group.state === "PENDING" || group.state === "RUNNING",
    ) ||
    session.analysis_progress?.summary_state === "WAITING" ||
    session.analysis_progress?.summary_state === "PROCESSING"
  );
}

function stageActivity(row: Stage) {
  const title = stageName(row);
  if (row.running > 0) {
    const extra = row.pending > 0 ? `，另有 ${row.pending} 项等待处理` : "";
    return {
      badge: "处理中",
      tone: "accent" as const,
      text: title + "处理中" + (row.running > 1 ? `（${row.running} 项）` : "") + extra,
    };
  }
  if (row.pending > 0)
    return {
      badge: "等待处理",
      tone: "neutral" as const,
      text: title + "等待处理" + (row.pending > 1 ? `（${row.pending} 项）` : ""),
    };
  if (row.reconciling > 0)
    return {
      badge: "待对账",
      tone: "warning" as const,
      text:
        title +
        "调用结果待对账，暂不重发" +
        (row.reconciling > 1 ? `（${row.reconciling} 项）` : ""),
    };
  return null;
}

function stageCurrentStatus(row: Stage) {
  const activity = stageActivity(row);
  if (activity) return activity;
  const title = stageName(row);
  if (row.unrecovered_failures > 0 && row.state === "SUCCESS")
    return {
      badge: "成功",
      tone: "success" as const,
      text: `${title}成功，仍有 ${row.unrecovered_failures} 项未恢复失败`,
    };
  if (row.state === "FAILED")
    return { badge: "失败", tone: "danger" as const, text: title + "失败" };
  if (row.state === "PARTIAL_SUCCESS")
    return { badge: "部分完成", tone: "warning" as const, text: title + "部分完成" };
  if (row.state === "SUCCESS")
    return { badge: "成功", tone: "success" as const, text: title + "成功" };
  const label = knownState(row.state) ? taskStateLabels[row.state] : row.state;
  return { badge: label, tone: "neutral" as const, text: title + label };
}

function hasProcessingError(session: ApiSchemas["LiveSession"]) {
  return (
    !!session.stage_health?.some(
      (row) =>
        row.unrecovered_failures > 0 ||
        row.reconciling > 0 ||
        row.state === "FAILED" ||
        row.state === "PARTIAL_SUCCESS",
    ) ||
    !!session.task_groups?.some(
      (group) => group.state === "FAILED" || group.state === "PARTIAL_SUCCESS",
    ) ||
    session.analysis_progress?.summary_state === "FAILED" ||
    session.analysis_progress?.summary_state === "PARTIAL"
  );
}

function processingErrorKey(session: ApiSchemas["LiveSession"]) {
  return JSON.stringify({
    groups: (session.task_groups ?? [])
      .filter((group) => group.state === "FAILED" || group.state === "PARTIAL_SUCCESS")
      .map((group) => [group.kind, group.state, group.task_id, group.count]),
    stages: (session.stage_health ?? [])
      .filter(
        (row) =>
          row.unrecovered_failures > 0 ||
          row.reconciling > 0 ||
          row.state === "FAILED" ||
          row.state === "PARTIAL_SUCCESS",
      )
      .map((row) => [
        row.kind,
        row.state,
        row.last_task_id,
        row.last_error,
        row.unrecovered_failures,
        row.reconciling,
      ]),
    summary: session.analysis_progress?.summary_state ?? null,
  });
}

function seenProcessingError(sessionId: string, key: string) {
  try {
    return sessionStorage.getItem("live-processing-seen:" + sessionId) === key;
  } catch {
    return false;
  }
}

function rememberProcessingError(sessionId: string, key: string) {
  try {
    sessionStorage.setItem("live-processing-seen:" + sessionId, key);
  } catch {
    /* 隐私模式仍允许当次关闭提示点 */
  }
}

function issueLabel(issue: Issue) {
  if (issue.scope) return issue.scope;
  if (issue.sequence !== null) return "分片 #" + String(issue.sequence);
  if (issue.start_ms !== null) return offset(issue.start_ms);
  return "任务 " + issue.task_id.slice(0, 8);
}

function RetryFailedAsr({ sessionId, taskId }: { sessionId: string; taskId: string }) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const retry = useMutation({
    retry: false,
    mutationFn: async () => {
      const { data } = await api.POST("/tasks/{id}/retry-failed-asr", {
        params: {
          path: { id: taskId },
          header: {
            "X-CSRF-Token": csrfToken,
            "Idempotency-Key": newIdempotencyKey(),
          },
        },
      });
      if (!data) throw new Error("重试请求未返回任务");
      return data;
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["live", "detail", sessionId] });
      void client.invalidateQueries({ queryKey: queryKeys.tasks });
      void client.invalidateQueries({ queryKey: queryKeys.snapshot });
    },
  });
  if (retry.data) {
    return (
      <span role="status" className="ml-auto inline-flex items-center gap-1 text-xs">
        <span className="text-success">已提交重试</span>
        <DialogClose asChild>
          <Link
            className="font-medium text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
            to={liveTaskHref(retry.data.task_id, sessionId)}
          >
            查看重试任务
          </Link>
        </DialogClose>
      </span>
    );
  }
  if (!confirming) {
    return (
      <button
        type="button"
        className="ml-auto rounded-md px-1.5 py-0.5 text-xs font-medium text-accent hover:bg-accent-soft focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
        onClick={() => setConfirming(true)}
      >
        重试转写
      </button>
    );
  }
  const message = isProblemError(retry.error)
    ? retry.error.message
    : retry.error instanceof Error
      ? retry.error.message
      : null;
  return (
    <div className="w-full rounded-lg border border-warning/30 bg-warning/5 px-2.5 py-2">
      <p className="text-xs leading-5 text-secondary">
        将复用原音频和冻结的识别配置；如使用付费服务，会新增一次识别费用。成功后原失败保护自动释放。
      </p>
      {message && (
        <p role="alert" className="mt-1 text-xs text-danger">
          {message}
        </p>
      )}
      <div className="mt-2 flex flex-wrap gap-2">
        <Button
          size="compact"
          disabled={retry.isPending}
          onClick={() => {
            retry.reset();
            setConfirming(false);
          }}
        >
          取消
        </Button>
        <Button
          size="compact"
          variant="primary"
          loading={retry.isPending}
          loadingLabel="提交中"
          onClick={() => retry.mutate()}
        >
          确认重试
        </Button>
      </div>
    </div>
  );
}

const cardTones: Record<StatusTone, string> = {
  neutral: "border-border bg-surface",
  accent: "border-accent/30 bg-accent-soft/35",
  success: "border-border bg-surface",
  warning: "border-warning/30 bg-warning/5",
  danger: "border-danger/30 bg-danger/5",
};

const stepTones: Record<StatusTone, string> = {
  neutral: "border-border bg-surface-muted text-secondary",
  accent: "border-accent/25 bg-accent-soft text-accent",
  success: "border-success/20 bg-success/10 text-success",
  warning: "border-warning/25 bg-warning/10 text-warning",
  danger: "border-danger/25 bg-danger/10 text-danger",
};

function SummaryNote({ progress, sessionId }: { progress: Progress; sessionId?: string }) {
  const busy = summaryBusy(progress);
  return (
    <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-border/80 bg-surface-muted/60 px-2.5 py-2 text-xs">
      {busy && <Spinner className="size-3.5 shrink-0 text-accent" />}
      <p role="status" className="min-w-[13rem] flex-1 leading-5 text-secondary">
        {progress.summary_message}
      </p>
      {progress.task_id && (
        <DialogClose asChild>
          <Link
            className="ml-auto shrink-0 font-medium text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
            to={
              sessionId ? liveTaskHref(progress.task_id, sessionId) : "/tasks/" + progress.task_id
            }
          >
            查看整场处理任务
          </Link>
        </DialogClose>
      )}
    </div>
  );
}

function StageCard({
  sessionId,
  row,
  summary,
}: {
  sessionId: string;
  row: Stage;
  summary?: Progress | null | undefined;
}) {
  const [showAllIssues, setShowAllIssues] = useState(false);
  const recovered = row.state === "SUCCESS" && !!row.last_error;
  const error = taskReasonLabel(row.last_error) ?? row.last_error;
  const title = stageName(row);
  const status = stageCurrentStatus(row);
  const step = stageRank(row.kind) + 1;
  const hiddenIssues = Math.max(0, row.issues.length - issuePreviewLimit);
  const visibleIssues = showAllIssues ? row.issues : row.issues.slice(0, issuePreviewLimit);
  const stats = (
    [
      ["积压", row.pending, { state: "active" }],
      ["运行", row.running, { state: "RUNNING" }],
      ["重试", row.retries, {}],
      ["历史异常", row.failures, { state: "failed" }],
      ["未恢复失败", row.unrecovered_failures, { state: "failed", unrecovered: true }],
      ["待对账", row.reconciling, { state: "RETRY_WAITING" }],
    ] as const
  ).filter(([, value]) => value > 0);
  const directTaskId =
    row.kind === "live.final_timeline" || row.kind === "live.summary" ? row.last_task_id : null;
  return (
    <li
      className={cn(
        "rounded-xl border px-3.5 py-3 transition-colors duration-150",
        cardTones[status.tone],
      )}
    >
      <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
        <span
          aria-hidden
          className={cn(
            "mt-0.5 grid size-7 shrink-0 place-items-center rounded-full border text-[11px] font-semibold tabular-nums",
            stepTones[status.tone],
          )}
        >
          {step <= stageOrder.length ? String(step).padStart(2, "0") : "·"}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <strong className="text-sm font-semibold text-ink">{title}</strong>
            <StatusBadge tone={status.tone}>{status.badge}</StatusBadge>
            {row.unrecovered_failures > 0 && row.state === "SUCCESS" && (
              <span className="text-xs text-warning">未恢复失败 {row.unrecovered_failures}</span>
            )}
          </div>
          <p role="status" className="mt-1 flex items-center gap-1.5 text-xs text-secondary">
            {status.tone === "accent" && <Spinner className="size-3 shrink-0 text-accent" />}
            <span>{status.text}</span>
          </p>
        </div>
        <DialogClose asChild>
          <Link
            className="inline-flex shrink-0 items-center gap-0.5 rounded-md px-1.5 py-0.5 text-xs font-medium text-accent hover:bg-accent-soft focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
            to={
              directTaskId
                ? liveTaskHref(directTaskId, sessionId)
                : sessionTasksHref(sessionId, { kind: row.kind })
            }
          >
            查看任务
          </Link>
        </DialogClose>
      </div>
      <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-2">
        {stats.length ? (
          <dl className="flex min-w-0 flex-wrap gap-1.5 text-xs">
            {stats.map(([label, value, filter]) => (
              <div
                key={label}
                className="inline-flex items-center gap-1 rounded-md border border-border/70 bg-surface-muted/75 px-2 py-1"
              >
                <dt className="text-muted">{label}</dt>
                <dd className="tabular-nums text-ink">
                  <DialogClose asChild>
                    <Link
                      className="rounded-sm font-semibold text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
                      to={sessionTasksHref(sessionId, { kind: row.kind, ...filter })}
                    >
                      {value}
                    </Link>
                  </DialogClose>
                </dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="text-xs text-secondary">当前无积压、运行或异常</p>
        )}
        <span className="ml-auto text-[11px] text-muted">
          最后更新 {formatBeijingTime(row.last_at)}
        </span>
      </div>
      {error && (
        <p
          className={cn("mt-2 break-all text-xs", recovered ? "text-secondary" : "text-warning")}
          title={row.last_error ?? undefined}
        >
          {recovered ? "历史异常" : "最近异常"} {error}
        </p>
      )}
      {row.issues.length > 0 && (
        <ul className="mt-2 space-y-1.5">
          {visibleIssues.map((issue) => (
            <li
              key={issue.task_id}
              className="flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md bg-surface-muted/60 px-2 py-1.5 text-xs"
            >
              <DialogClose asChild>
                <Link
                  className="font-medium text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                  to={liveTaskHref(issue.task_id, sessionId)}
                >
                  {issueLabel(issue)}
                </Link>
              </DialogClose>
              <span className="text-warning">
                {taskReasonLabel(issue.reason) ?? issue.reason ?? issue.state}
              </span>
              {issue.start_ms !== null && (
                <DialogClose asChild>
                  <Link
                    className="ml-auto font-medium text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                    to={"/live/" + sessionId}
                    state={{
                      taskSession: sessionId,
                      taskStart: issue.start_ms,
                      taskSequence: issue.sequence ?? undefined,
                      livePanel: "逐字稿",
                    }}
                  >
                    定位
                  </Link>
                </DialogClose>
              )}
              {row.kind === "live_segment.asr" &&
                issue.state === "FAILED" &&
                issue.asr_retry_available && (
                  <RetryFailedAsr sessionId={sessionId} taskId={issue.task_id} />
                )}
            </li>
          ))}
          {hiddenIssues > 0 && (
            <li>
              <button
                type="button"
                aria-expanded={showAllIssues}
                onClick={() => setShowAllIssues((value) => !value)}
                className="inline-flex items-center gap-1 rounded-md px-1 py-0.5 text-xs font-medium text-accent hover:bg-accent-soft focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
              >
                {showAllIssues ? "收起失败分片" : `展开其余 ${hiddenIssues} 项失败`}
                <ChevronDown
                  aria-hidden
                  className={cn("size-3.5 transition-transform", showAllIssues && "rotate-180")}
                />
              </button>
            </li>
          )}
          {row.unrecovered_failures > row.issues.length && (
            <li>
              <DialogClose asChild>
                <Link
                  className="text-xs font-medium text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                  to={sessionTasksHref(sessionId, {
                    kind: row.kind,
                    state: "failed",
                    unrecovered: true,
                  })}
                >
                  还有 {row.unrecovered_failures - row.issues.length} 项未恢复失败
                </Link>
              </DialogClose>
            </li>
          )}
        </ul>
      )}
      {summary && <SummaryNote progress={summary} sessionId={sessionId} />}
    </li>
  );
}

function summaryBadge(progress: Progress) {
  if (progress.summary_state === "FAILED") return { label: "失败", tone: "danger" as const };
  if (progress.summary_state === "PARTIAL") return { label: "部分完成", tone: "warning" as const };
  if (progress.summary_state === "READY") return { label: "已生成", tone: "success" as const };
  if (progress.summary_state === "CANCELLED") return { label: "已取消", tone: "neutral" as const };
  if (progress.summary_state === "UNAVAILABLE")
    return { label: "无可用逐字稿", tone: "neutral" as const };
  if (summaryBusy(progress))
    return {
      label: progress.summary_state === "PROCESSING" ? "处理中" : "等待处理",
      tone: "accent" as const,
    };
  return { label: "暂无状态", tone: "neutral" as const };
}

function SummaryOnlyCard({ progress, sessionId }: { progress: Progress; sessionId: string }) {
  const badge = summaryBadge(progress);
  return (
    <li className={cn("rounded-xl border px-3.5 py-3", cardTones[badge.tone])}>
      <div className="flex items-start gap-x-3">
        <span
          aria-hidden
          className={cn(
            "mt-0.5 grid size-7 shrink-0 place-items-center rounded-full border text-[11px] font-semibold tabular-nums",
            stepTones[badge.tone],
          )}
        >
          06
        </span>
        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <strong className="text-sm font-semibold text-ink">下播整场总结</strong>
            <StatusBadge tone={badge.tone}>{badge.label}</StatusBadge>
          </div>
          <SummaryNote progress={progress} sessionId={sessionId} />
        </div>
      </div>
    </li>
  );
}

function ProcessingOverview({
  rows,
  progress,
}: {
  rows: Stage[];
  progress?: Progress | null | undefined;
}) {
  const hasSummaryRow = rows.some((row) => row.kind === "live.summary");
  const summaryOnly = progress && !hasSummaryRow ? progress : undefined;
  const total = rows.length + (summaryOnly ? 1 : 0);
  if (!total) return null;
  const activeRows = rows.filter(
    (row) => row.running > 0 || row.pending > 0 || row.reconciling > 0,
  ).length;
  const active = activeRows + (summaryBusy(summaryOnly) ? 1 : 0);
  const failed =
    rows.some((row) => row.unrecovered_failures > 0 || row.state === "FAILED") ||
    summaryOnly?.summary_state === "FAILED";
  const unavailable = summaryOnly?.summary_state === "UNAVAILABLE";
  const warning =
    rows.some(
      (row) =>
        row.reconciling > 0 ||
        row.state === "PARTIAL_SUCCESS" ||
        (row.unrecovered_failures > 0 && row.state === "SUCCESS"),
    ) || unavailable;
  const attention =
    rows.filter(
      (row) =>
        row.unrecovered_failures > 0 ||
        row.reconciling > 0 ||
        row.state === "FAILED" ||
        row.state === "PARTIAL_SUCCESS",
    ).length + (summaryOnly?.summary_state === "FAILED" || unavailable ? 1 : 0);
  const done =
    rows.filter(
      (row) =>
        row.running === 0 &&
        row.pending === 0 &&
        row.reconciling === 0 &&
        row.unrecovered_failures === 0 &&
        ["SUCCESS", "PARTIAL_SUCCESS"].includes(row.state),
    ).length + (summaryOnly?.summary_state === "READY" ? 1 : 0);
  const tone: StatusTone = failed
    ? "danger"
    : warning || attention > 0
      ? "warning"
      : active > 0
        ? "accent"
        : "success";
  const headline = failed
    ? active > 0
      ? "本场处理中，存在需要关注的异常"
      : "本场有阶段需要关注"
    : warning || attention > 0
      ? "本场有阶段待对账或部分完成"
      : active > 0
        ? "本场正在处理"
        : "本场阶段任务已结束";
  const counts = [
    `共 ${total} 个阶段`,
    active > 0 ? `${active} 个进行中` : null,
    attention > 0 ? `${attention} 个待关注` : null,
    done > 0 ? `${done} 个已完成` : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const overviewTones: Record<StatusTone, string> = {
    danger: "border-danger/30 bg-danger/5",
    warning: "border-warning/30 bg-warning/5",
    accent: "border-accent/25 bg-accent-soft/45",
    success: "border-success/25 bg-success/5",
    neutral: "border-border bg-surface-muted/50",
  };
  return (
    <div
      role="status"
      aria-label="本场处理概况"
      className={cn(
        "flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border px-3.5 py-3",
        overviewTones[tone],
      )}
    >
      <span className={cn("grid size-8 shrink-0 place-items-center rounded-full", stepTones[tone])}>
        {tone === "accent" ? (
          <Spinner className="size-4 text-accent" />
        ) : tone === "success" ? (
          <CircleCheck aria-hidden className="size-4" />
        ) : (
          <CircleAlert aria-hidden className="size-4" />
        )}
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold text-ink">{headline}</p>
        <p className="mt-0.5 text-xs text-secondary">
          {counts}
          {active > 0 ? " · 状态自动更新" : ""}
        </p>
      </div>
    </div>
  );
}

export function LiveProcessing({ session }: { session: ApiSchemas["LiveSession"] }) {
  const rawRows = session.stage_health;
  const progress = session.analysis_progress;
  const rows = [...(rawRows ?? [])]
    .filter((row) => row.kind !== "live.final_timeline")
    .sort((left, right) => stageRank(left.kind) - stageRank(right.kind))
    .map((row) =>
      row.kind === "live.summary" && progress?.summary_state === "PARTIAL"
        ? { ...row, state: "PARTIAL_SUCCESS" as const }
        : row,
    );
  const error = hasProcessingError(session);
  const errorKey = processingErrorKey(session);
  const delay = liveDelay(session);
  const active = sessionTasksActive(session);
  const [seenError, setSeenError] = useState(() => seenProcessingError(session.id, errorKey));
  useEffect(() => {
    setSeenError(seenProcessingError(session.id, errorKey));
  }, [session.id, errorKey]);
  if (!rawRows && !session.task_groups?.length && !delay && !progress) return null;
  const hasSummaryRow = rows.some((row) => row.kind === "live.summary");
  return (
    <Dialog
      onOpenChange={(open) => {
        if (open && error) {
          rememberProcessingError(session.id, errorKey);
          setSeenError(true);
        }
      }}
    >
      <DialogTrigger asChild>
        <Button
          title={active ? "本场 AI 处理进行中，查看进度和覆盖率" : "查看 AI 处理进度和覆盖率"}
          aria-label="AI 处理进度"
          className="relative @max-[36rem]:size-8 @max-[36rem]:px-0"
        >
          {active ? (
            <>
              <ListChecks aria-hidden className="@max-[36rem]:hidden" />
              <span data-testid="processing-active">
                <Spinner className="text-accent" />
              </span>
            </>
          ) : (
            <ListChecks aria-hidden />
          )}
          <span className="@max-[36rem]:sr-only">AI 处理进度</span>
          {error && !seenError && (
            <span
              aria-hidden
              className="size-1.5 rounded-full bg-danger @max-[36rem]:absolute @max-[36rem]:top-1 @max-[36rem]:right-1"
              data-testid="processing-error"
            />
          )}
        </Button>
      </DialogTrigger>
      <DialogContent variant="large">
        <DialogHeader>
          <DialogTitle icon={ListChecks}>AI 处理进度</DialogTitle>
          <DialogDescription>
            按业务阶段查看本场 AI 处理状态、失败分片和已登记覆盖率。
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-4">
          <ProcessingOverview rows={rows} progress={progress} />
          {delay && (
            <p
              role="status"
              className="rounded-lg border border-warning/25 bg-warning/10 px-3 py-2 text-xs text-warning"
            >
              本场 {delay}
            </p>
          )}
          {progress && <MediaCoverage progress={progress} />}
          {rows.length || progress ? (
            <section className="space-y-2">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h3 className="text-sm font-semibold">处理阶段与分支</h3>
                <span className="text-xs text-muted">历史异常与未恢复失败分开统计</span>
              </div>
              <ul aria-label="本场任务状态" className="space-y-2">
                {rows.map((row) => (
                  <StageCard
                    key={row.kind}
                    sessionId={session.id}
                    row={row}
                    summary={row.kind === "live.summary" ? progress : undefined}
                  />
                ))}
                {progress && !hasSummaryRow && (
                  <SummaryOnlyCard progress={progress} sessionId={session.id} />
                )}
              </ul>
              <p className="text-[11px] leading-5 text-muted">
                历史异常包括已恢复的失败，未恢复失败仍待处理。待对账表示外部调用结果尚未确认，系统不会自动重发；重试只统计同一任务追加的执行次数。
              </p>
            </section>
          ) : (
            <p className="text-sm text-secondary">本场暂无处理任务。</p>
          )}
        </DialogBody>
        <DialogFooter className="justify-between">
          <DialogClose asChild>
            <Link
              className="inline-flex items-center rounded-md px-2 py-1.5 text-xs font-medium text-accent hover:bg-accent-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
              to={sessionTasksHref(session.id)}
            >
              查看本场全部任务
            </Link>
          </DialogClose>
          <DialogClose asChild>
            <Button>关闭</Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
