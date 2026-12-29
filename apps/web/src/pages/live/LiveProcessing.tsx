import { useTabState } from "../../stores/tabState";
import { ProgressPanel, type ProgressView, type Inspection } from "./ProgressPanel";
import { summaryBadge, summaryBusy, summaryTiming } from "./summaryState";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Clock3, CircleAlert, CircleCheck, ListChecks, RotateCw } from "lucide-react";
import { Link, useLocation } from "react-router-dom";
import type { ApiSchemas } from "../../api/client";
import {
  reprocessBusy,
  sessionTasksRunning,
  failedGroups,
  stageFailed,
  stageName,
  stageCurrentStatus,
} from "./stageStatus";
import { StatusBadge, type StatusTone } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { InlineLoading, Spinner } from "../../components/ui/skeleton";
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
import { ReprocessForm } from "./LiveReprocess";
import type { ReprocessDraft } from "./useReprocessSegments";
import { MediaCoverage } from "./MediaCoverage";
import { liveDelay } from "./sessionPresentation";
import { sessionTasksHref } from "./sessionTasks";

type Stage = ApiSchemas["LiveStageHealth"];
type Progress = ApiSchemas["LiveAnalysisProgress"] & { reportIssue?: string | undefined };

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

function processingErrorKey(session: ApiSchemas["LiveSession"]) {
  const groups = failedGroups(session);
  const stages = (session.stage_health ?? []).filter(
    (row) => stageFailed(row) || row.reconciling > 0,
  );
  const progress = session.analysis_progress;
  const summary =
    progress?.summary_state === "FAILED" || progress?.summary_wait_reason === "RECONCILE"
      ? [progress.summary_state, progress.task_id, progress.summary_wait_reason]
      : null;
  if (!groups.length && !stages.length && !summary) return "";
  return JSON.stringify({
    groups: groups.map((group) => [group.kind, group.task_id, group.count]),
    stages: stages.map((row) => [
      row.kind,
      row.last_task_id,
      row.last_error,
      row.unrecovered_failures,
      row.reconciling,
    ]),
    summary,
  });
}

function summaryStageBadge(progress: Progress, row?: Stage) {
  if (row && row.reconciling > 0) return { label: "待对账", tone: "warning" as const };
  if (progress.reportIssue) return { label: "待核对", tone: "warning" as const };
  return summaryBadge(progress);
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
        {progress.reportIssue ?? progress.summary_message}
        {summaryTiming(progress) && <span className="block">{summaryTiming(progress)}</span>}
      </p>
      {progress.task_id && (
        <Link
          data-id="summary"
          className="ml-auto shrink-0 font-medium text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          to={sessionId ? liveTaskHref(progress.task_id, sessionId) : "/tasks/" + progress.task_id}
        >
          查看当前处理任务
        </Link>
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
  const badge = summary ? summaryStageBadge(summary, row) : null;
  const status = badge
    ? { badge: badge.label, tone: badge.tone, text: "" }
    : stageCurrentStatus(row);
  const step = stageRank(row.kind) + 1;
  const recovered = Math.max(0, row.failures - row.unrecovered_failures);
  const outcomes = [
    ["recovered", recovered, "已恢复", "次", "text-success"],
    ["unresolved", row.unrecovered_failures, "待处理", "项", "text-danger"],
  ] as const;
  const stats = (
    [
      ["积压", row.pending, { metric: "pending" }],
      ["运行", row.running, { state: "RUNNING" }],
      ["重试", row.retries, { metric: "retries" }],
      ["待对账", row.reconciling, { metric: "reconciling" }],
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
            {outcomes.map(([metric, count, label, unit, tone]) =>
              count > 0 ? (
                <Link
                  key={metric}
                  data-id={metric + row.kind}
                  className={cn(
                    "rounded-sm text-xs font-medium underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent",
                    tone,
                  )}
                  to={sessionTasksHref(sessionId, { kind: row.kind, metric })}
                >
                  {label} {count} {unit}
                </Link>
              ) : null,
            )}
          </div>
          {!summary && (
            <p role="status" className="mt-1 flex items-center gap-1.5 text-xs text-secondary">
              {row.running > 0 && status.tone === "accent" && (
                <Spinner className="size-3 shrink-0 text-accent" />
              )}
              <span>{status.text}</span>
            </p>
          )}
        </div>
        <Link
          data-id={"list" + row.kind}
          className="inline-flex shrink-0 items-center gap-0.5 rounded-md px-1.5 py-0.5 text-xs font-medium text-accent hover:bg-accent-soft focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
          to={sessionTasksHref(sessionId, { kind: row.kind })}
        >
          查看任务
        </Link>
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
                  <Link
                    data-id={label + row.kind}
                    className="rounded-sm font-semibold text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent"
                    to={sessionTasksHref(sessionId, { kind: row.kind, ...filter })}
                  >
                    {value}
                  </Link>
                </dd>
              </div>
            ))}
          </dl>
        ) : !stageFailed(row) && !recovered ? (
          <p className="text-xs text-secondary">当前无积压、运行或异常</p>
        ) : null}
        <span className="ml-auto text-[11px] text-muted">
          最后更新 {formatBeijingTime(row.last_at)}
        </span>
      </div>
      {summary && <SummaryNote progress={summary} sessionId={sessionId} />}
    </li>
  );
}

function SummaryOnlyCard({ progress, sessionId }: { progress: Progress; sessionId: string }) {
  const badge = summaryStageBadge(progress);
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
  const summaryRow = rows.find((row) => row.kind === "live.summary");
  const stages = rows.filter((row) => !progress || row !== summaryRow);
  const total = stages.length + (progress ? 1 : 0);
  if (!total) return null;
  const active =
    stages.filter((row) => row.running > 0 || row.pending > 0).length +
    (summaryBusy(progress) ? 1 : 0);
  const failed = rows.some(stageFailed) || progress?.summary_state === "FAILED";
  const badge = progress && summaryStageBadge(progress, summaryRow);
  const summaryAttention =
    progress &&
    (badge?.tone === "warning" ||
      badge?.tone === "danger" ||
      progress.summary_state === "UNAVAILABLE" ||
      (summaryRow && stageFailed(summaryRow)));
  const attention =
    stages.filter((row) => stageFailed(row) || row.reconciling > 0).length +
    (summaryAttention ? 1 : 0);
  const done =
    stages.filter((row) => stageCurrentStatus(row).tone === "success").length +
    (badge?.tone === "success" && !summaryAttention ? 1 : 0);
  const tone: StatusTone = failed
    ? "danger"
    : attention
      ? "warning"
      : active
        ? "accent"
        : done === total
          ? "success"
          : "neutral";
  const headline = attention
    ? failed && active
      ? "本场处理中，存在需要关注的异常"
      : "本场有阶段需要关注"
    : active
      ? "本场正在处理"
      : done === total
        ? "本场阶段任务已结束"
        : "本场处理进度";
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
        {tone === "accent" &&
        (rows.some((row) => row.running > 0) || progress?.summary_state === "PROCESSING") ? (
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
  reportIssue,
  allowReprocess = false,
  inspection,
  onInspect,
}: {
  session: ApiSchemas["LiveSession"];
  allowReprocess?: boolean;
  inspection?: Inspection;
  onInspect?: (open: boolean) => void;
  defaultOpen?: boolean;
  reportIssue?: string | undefined;
}) {
  const rawRows = session.stage_health;
  const progress = session.analysis_progress && { ...session.analysis_progress, reportIssue };
  const rows = [...(rawRows ?? [])]
    .filter((row) => row.kind !== "live.final_timeline")
    .sort((left, right) => stageRank(left.kind) - stageRank(right.kind));
  const errorKey = processingErrorKey(session);
  const error = !!errorKey;
  const delay = liveDelay(session);
  const active = sessionTasksRunning(session);
  const waiting = rows.some((r) => r.pending > 0) || progress?.summary_state === "WAITING";
  const [saved, setSaved] = useTabState<ProgressView | null>("live.progress.return", null);
  // 明确定位分片、时间轴、总结或通知时，不能让上次的进度弹窗盖住目标。
  const { state } = useLocation() as {
    state: { taskSession?: unknown; noticeSession?: unknown } | null;
  };
  const locating = state?.taskSession === session.id || state?.noticeSession === session.id;
  const [view, setView] = useState<ProgressView>(() =>
    !locating && saved?.session === session.id && saved.returning
      ? saved
      : { session: session.id, expanded: {} },
  );
  const [restored, setRestored] = useState(false);
  const [seenError, setSeenError] = useState(() => seenProcessingError(session.id, errorKey));
  useEffect(() => {
    setSeenError(seenProcessingError(session.id, errorKey));
  }, [session.id, errorKey]);
  const [open, setOpen] = useState(defaultOpen || !!view.returning);
  useEffect(() => {
    if (locating && !open && saved) setSaved(null);
  }, [locating, open, saved, setSaved]);
  const [editing, setEditing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [draft, setDraft] = useState<ReprocessDraft>();
  const content = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const scrollTop = useRef(0);
  const busy = reprocessBusy(session);
  const detailed = session.processing && rows.every((row) => row.counts);
  const loading = !detailed && inspection?.loading;
  useEffect(() => {
    onInspect?.(open);
  }, [open, onInspect]);
  useLayoutEffect(() => {
    if (!open || !view.returning || restored) return;
    const handle = requestAnimationFrame(() => {
      const dialog = content.current;
      const body = dialog?.querySelector('[data-dialog-section="body"]');
      if (!dialog || !body) return;
      const target = Array.from(dialog.querySelectorAll<HTMLElement>("[data-id]")).find(
        (el) => el.dataset.id === view.focus && !el.closest("[hidden]"),
      );
      // 简版和完整进度均有任务入口。只有简版时，等待尚未出现的明细链接。
      if (!target && !detailed) return;
      body.scrollTop = view.scroll ?? 0;
      (target ?? dialog).focus({ preventScroll: true });
      target?.scrollIntoView({ block: "nearest" });
      setRestored(true);
      setSaved(null);
    });
    return () => cancelAnimationFrame(handle);
  }, [open, view, detailed, restored, setSaved]);
  function leave() {
    setSaved(null);
    setRestored(false);
    setOpen(false);
    setView({ session: session.id, expanded: {} });
  }

  useLayoutEffect(() => {
    const dialog = content.current;
    if (!open || !dialog) return;
    if (editing) {
      // 返回选片时，列表可能已经把焦点放回上次选择。
      if (!dialog.contains(document.activeElement))
        dialog
          .querySelector<HTMLElement>('input:checked, [data-dialog-section="footer"] button')
          ?.focus({ preventScroll: true });
    } else if (draft) {
      const body = dialog.querySelector('[data-dialog-section="body"]');
      if (body) body.scrollTop = scrollTop.current;
      (trigger.current ?? dialog).focus({ preventScroll: true });
    }
  }, [open, editing, draft]);
  if (!rawRows && !session.task_groups?.length && !delay && !progress && !allowReprocess && !open)
    return null;
  const hasSummaryRow = rows.some((row) => row.kind === "live.summary");
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (submitting) return;
        if (!next) {
          leave();
          return;
        }
        setOpen(true);
        setEditing(false);
        setDraft(undefined);
        if (error) {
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
          ) : waiting ? (
            <Clock3 aria-hidden className="text-warning" />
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
      <DialogContent
        ref={content}
        onClickCapture={(e) => {
          const a = e.target instanceof Element ? e.target.closest("a") : null;
          if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
          setSaved({
            ...view,
            session: session.id,
            returning: true,
            scroll: e.currentTarget.querySelector('[data-dialog-section="body"]')?.scrollTop ?? 0,
            focus: a.dataset.id ?? "",
            previousCount: a.textContent,
          });
        }}

        variant="large"
        className={editing ? "h-[min(680px,var(--cap))]" : loading ? "h-[var(--cap)]" : undefined}
      >
        {editing ? (
          <ReprocessForm
            session={session}
            busy={busy || !allowReprocess}
            setSubmitting={setSubmitting}
            draft={draft}
            onBack={(value) => {
              setDraft(value);
              setEditing(false);
            }}
          />
        ) : (
          <>
            <DialogHeader>
              <DialogTitle icon={ListChecks}>AI 处理进度</DialogTitle>
              <DialogDescription>
                {session.creator_name ?? session.platform_nickname ?? "本场直播"} ·{" "}
                {session.platform === "douyin" ? "抖音" : "B站"} ·{" "}
                {formatBeijingTime(session.started_at ?? session.detected_at)}
                {inspection?.synced
                  ? " · 最近同步 " + formatBeijingTime(new Date(inspection.synced).toISOString())
                  : ""}
              </DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-4">
              {inspection?.failed && (
                <p role="alert" className="flex items-center gap-2 text-sm text-warning">
                  同步失败，显示上次结果，待更新。
                  <Button size="compact" onClick={inspection.retry}>
                    重试
                  </Button>
                </p>
              )}
              {restored && view.previousCount && (
                <p className="text-xs text-secondary">
                  上次查看「{view.previousCount}」，任务状态变化后以最新统计为准。
                </p>
              )}
              {inspection?.retryReport && (
                <Button size="compact" onClick={inspection.retryReport}>
                  重新读取整场总结
                </Button>
              )}
              {loading ? (
                <InlineLoading label="正在读取处理进度" className="h-full w-full justify-center" />
              ) : detailed && session.processing ? (
                <ProgressPanel
                  session={session}
                  data={session.processing}
                  inspection={inspection}
                  reportIssue={reportIssue}
                  view={view}
                  update={setView}
                  seek={(ms) => {
                    if (!inspection?.seek.current) return;
                    inspection.seek.current(ms);
                    leave();
                  }}
                />
              ) : (
                <>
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
                        <span className="text-xs text-muted">点击次数或项数查看对应任务</span>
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
                        已恢复表示后续任务已补齐原失败内容。待处理只统计尚未恢复的失败。待对账表示外部调用结果尚未确认，系统不会自动重发。重试只统计同一任务追加的执行次数。
                      </p>
                    </section>
                  ) : (
                    <p className="text-sm text-secondary">本场暂无处理任务。</p>
                  )}
                </>
              )}
            </DialogBody>
            <DialogFooter className="justify-between">
              <Link
                data-id="all-tasks"
                className="inline-flex items-center rounded-md px-2 py-1.5 text-xs font-medium text-accent hover:bg-accent-soft focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                to={sessionTasksHref(session.id)}
              >
                查看本场全部任务
              </Link>
              <div className="flex flex-wrap gap-2">
                {allowReprocess && !busy && (
                  <Button
                    ref={trigger}
                    onClick={() => {
                      scrollTop.current =
                        content.current?.querySelector('[data-dialog-section="body"]')?.scrollTop ??
                        0;
                      setEditing(true);
                    }}
                  >
                    <RotateCw aria-hidden />
                    重新处理
                  </Button>
                )}
                <DialogClose asChild>
                  <Button>关闭</Button>
                </DialogClose>
              </div>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
