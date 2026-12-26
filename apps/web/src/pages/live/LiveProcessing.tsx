import { summaryBadge, summaryBusy, summaryTiming } from "./summaryState";
import { useEffect, useState } from "react";
import { CircleAlert, CircleCheck, ListChecks } from "lucide-react";
import { Link } from "react-router-dom";
import type { ApiSchemas } from "../../api/client";
import { stageName, stageCurrentStatus } from "./stageStatus";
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
import { cn, formatBeijingTime } from "../../lib/utils";

import { liveTaskHref } from "../taskPresentation";
import { MediaCoverage } from "./MediaCoverage";
import { liveDelay } from "./sessionPresentation";
import { sessionTasksHref } from "./sessionTasks";

type Stage = ApiSchemas["LiveStageHealth"];
type Progress = NonNullable<ApiSchemas["LiveSession"]["analysis_progress"]>;

const stageOrder = [
  "live_segment.asr",
  "live_segment.correct",
  "transcript.reading_layout",
  "live.topics",
  "live.summary",
] as const;

function stageRank(kind: string) {
  const index = (stageOrder as readonly string[]).indexOf(kind);
  return index < 0 ? stageOrder.length : index;
}

function sessionTasksActive(session: ApiSchemas["LiveSession"]) {
  return (
    !!session.stage_health?.some(
      (row) => row.running > 0 || (row.kind !== "live.summary" && row.pending > 0),
    ) ||
    !!session.task_groups?.some(
      (group) => group.state === "PENDING" || group.state === "RUNNING",
    ) ||
    session.analysis_progress?.summary_state === "PROCESSING"
  );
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
  const busy = progress.summary_state === "PROCESSING";
  return (
    <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border border-border/80 bg-surface-muted/60 px-2.5 py-2 text-xs">
      {busy && <Spinner className="size-3.5 shrink-0 text-accent" />}
      <p role="status" className="min-w-[13rem] flex-1 leading-5 text-secondary">
        {progress.summary_message}
        {summaryTiming(progress) && <span className="block">{summaryTiming(progress)}</span>}
      </p>
      {progress.task_id && (
        <DialogClose asChild>
          <Link
            className="ml-auto shrink-0 font-medium text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
            to={
              sessionId ? liveTaskHref(progress.task_id, sessionId) : "/tasks/" + progress.task_id
            }
          >
            查看当前处理任务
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
  const title = stageName(row);
  const badge = summary ? summaryBadge(summary) : null;
  const status = badge
    ? { badge: badge.label, tone: badge.tone, text: "" }
    : stageCurrentStatus(row);
  const step = stageRank(row.kind) + 1;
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
          {!summary && (
            <p role="status" className="mt-1 flex items-center gap-1.5 text-xs text-secondary">
              {status.tone === "accent" && <Spinner className="size-3 shrink-0 text-accent" />}
              <span>{status.text}</span>
            </p>
          )}
        </div>
        <DialogClose asChild>
          <Link
            className="inline-flex shrink-0 items-center gap-0.5 rounded-md px-1.5 py-0.5 text-xs font-medium text-accent hover:bg-accent-soft focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
            to={sessionTasksHref(sessionId, { kind: row.kind })}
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
      {summary && <SummaryNote progress={summary} sessionId={sessionId} />}
    </li>
  );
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
          {String(stageRank("live.summary") + 1).padStart(2, "0")}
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
  const summaryOnly = progress;
  const summaryRow = rows.find((row) => row.kind === "live.summary");
  if (progress) rows = rows.filter((row) => row.kind !== "live.summary");
  const total = rows.length + (summaryOnly ? 1 : 0);
  if (!total) return null;
  const activeRows = rows.filter(
    (row) => row.running > 0 || row.pending > 0 || row.reconciling > 0,
  ).length;
  const active = activeRows + (summaryBusy(summaryOnly) ? 1 : 0);
  const failed =
    rows.some((row) => row.unrecovered_failures > 0 || row.state === "FAILED") ||
    summaryOnly?.summary_state === "FAILED";
  const summaryWarning =
    (summaryOnly?.summary_state === "WAITING" && summaryBadge(summaryOnly).tone === "warning") ||
    summaryOnly?.summary_state === "UNAVAILABLE" ||
    summaryOnly?.summary_state === "PARTIAL" ||
    Boolean(summaryRow?.unrecovered_failures || summaryRow?.reconciling);
  const warning =
    rows.some(
      (row) =>
        row.reconciling > 0 ||
        row.state === "PARTIAL_SUCCESS" ||
        (row.unrecovered_failures > 0 && row.state === "SUCCESS"),
    ) || summaryWarning;
  const attention =
    rows.filter(
      (row) =>
        row.unrecovered_failures > 0 ||
        row.reconciling > 0 ||
        row.state === "FAILED" ||
        row.state === "PARTIAL_SUCCESS",
    ).length + (summaryOnly?.summary_state === "FAILED" || summaryWarning ? 1 : 0);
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
      ? summaryOnly?.summary_state === "WAITING"
        ? "本场有阶段需要关注"
        : "本场有阶段待对账或部分完成"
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

export function LiveProcessing({
  session,
  defaultOpen = false,
}: {
  session: ApiSchemas["LiveSession"];
  defaultOpen?: boolean;
}) {
  const rawRows = session.stage_health;
  const progress = session.analysis_progress;
  const rows = [...(rawRows ?? [])]
    .filter((row) => row.kind !== "live.final_timeline")
    .sort((left, right) => stageRank(left.kind) - stageRank(right.kind));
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
      defaultOpen={defaultOpen}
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
            按业务阶段查看本场 AI 处理状态、错误统计和已登记覆盖率。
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
