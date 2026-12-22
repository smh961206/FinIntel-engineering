import { useEffect, useState } from "react";
import { ListChecks } from "lucide-react";
import { Link } from "react-router-dom";
import { type ApiSchemas } from "../../api/client";
import { taskStateLabels } from "../../components/taskStatus";
import { StatusBadge } from "../../components/ui/badge";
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
import type { Task } from "../../api/tasks";
import { taskReasonLabel, taskTitle } from "../taskPresentation";
import { MediaCoverage } from "./MediaCoverage";
import { liveDelay } from "./sessionPresentation";
import { sessionTasksHref } from "./sessionTasks";
import { offset } from "./playbackTime";

type Stage = ApiSchemas["LiveStageHealth"];
type Issue = ApiSchemas["LiveStageIssue"];

function knownState(state: string): state is Task["state"] {
  return Object.hasOwn(taskStateLabels, state);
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
  const title = taskTitle(row.kind) || row.stage;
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
  const title = taskTitle(row.kind) || row.stage;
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
    session.analysis_progress?.summary_state === "FAILED"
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

function StageCard({ sessionId, row }: { sessionId: string; row: Stage }) {
  const recovered = row.state === "SUCCESS" && !!row.last_error;
  const error = taskReasonLabel(row.last_error) ?? row.last_error;
  const title = taskTitle(row.kind) || row.stage;
  const status = stageCurrentStatus(row);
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
    <li className="space-y-2 rounded-lg border border-border bg-surface px-3 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong className="text-sm text-ink">{title}</strong>
        <div className="flex items-center gap-2">
          <StatusBadge tone={status.tone}>{status.badge}</StatusBadge>
          {row.unrecovered_failures > 0 && row.state === "SUCCESS" && (
            <span className="text-xs text-warning">未恢复失败 {row.unrecovered_failures}</span>
          )}
          <DialogClose asChild>
            <Link
              className="text-xs font-medium text-accent hover:underline"
              to={sessionTasksHref(sessionId, { kind: row.kind })}
            >
              查看任务
            </Link>
          </DialogClose>
        </div>
      </div>
      <p role="status" className="text-xs text-secondary">
        {status.text}
      </p>
      {stats.length ? (
        <dl className="flex flex-wrap gap-1.5 text-xs">
          {stats.map(([label, value, filter]) => (
            <div
              key={label}
              className="inline-flex items-center gap-1 rounded-md bg-surface-muted px-2 py-1"
            >
              <dt className="text-muted">{label}</dt>
              <dd className="tabular-nums text-ink">
                <DialogClose asChild>
                  <Link
                    className="font-medium text-accent hover:underline"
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
      <p className="text-xs text-muted">最后更新 {formatBeijingTime(row.last_at)}</p>
      {error && (
        <p
          className={cn("break-all text-xs", recovered ? "text-secondary" : "text-warning")}
          title={row.last_error ?? undefined}
        >
          {recovered ? "历史异常" : "最近异常"} {error}
        </p>
      )}
      {row.issues.length > 0 && (
        <ul className="space-y-1">
          {row.issues.map((issue) => (
            <li key={issue.task_id} className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
              <DialogClose asChild>
                <Link className="text-accent hover:underline" to={"/tasks/" + issue.task_id}>
                  {issueLabel(issue)}
                </Link>
              </DialogClose>
              <span className="text-warning">
                {taskReasonLabel(issue.reason) ?? issue.reason ?? issue.state}
              </span>
              {issue.start_ms !== null && (
                <DialogClose asChild>
                  <Link
                    className="text-accent hover:underline"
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
            </li>
          ))}
          {row.unrecovered_failures > row.issues.length && (
            <li>
              <DialogClose asChild>
                <Link
                  className="text-xs text-accent hover:underline"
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
    </li>
  );
}

export function LiveProcessing({ session }: { session: ApiSchemas["LiveSession"] }) {
  const rows = session.stage_health;
  const error = hasProcessingError(session);
  const errorKey = processingErrorKey(session);
  const delay = liveDelay(session);
  const progress = session.analysis_progress;
  const active = sessionTasksActive(session);
  const [seenError, setSeenError] = useState(() => seenProcessingError(session.id, errorKey));
  useEffect(() => {
    setSeenError(seenProcessingError(session.id, errorKey));
  }, [session.id, errorKey]);
  if (!rows && !session.task_groups?.length && !delay && !progress) return null;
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
          title={active ? "本场任务处理中，查看处理进度和覆盖率" : "查看处理进度和覆盖率"}
          aria-label="处理进度"
          className="relative @max-[32rem]:size-8 @max-[32rem]:px-0"
        >
          {active ? (
            <>
              <ListChecks aria-hidden className="@max-[32rem]:hidden" />
              <span data-testid="processing-active">
                <Spinner className="text-accent" />
              </span>
            </>
          ) : (
            <ListChecks aria-hidden />
          )}
          <span className="@max-[32rem]:sr-only">处理进度</span>
          {error && !seenError && (
            <span
              aria-hidden
              className="size-1.5 rounded-full bg-danger @max-[32rem]:absolute @max-[32rem]:top-1 @max-[32rem]:right-1"
              data-testid="processing-error"
            />
          )}
        </Button>
      </DialogTrigger>
      <DialogContent variant="large">
        <DialogHeader>
          <DialogTitle icon={ListChecks}>处理进度</DialogTitle>
          <DialogDescription>
            集中查看本场各类型任务的当前状态。历史异常包括已恢复的失败，未恢复失败仍待处理。待对账表示外部调用结果尚未确认，系统不会自动重发。重试只统计同一任务追加的执行次数。
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-4">
          {progress && <MediaCoverage progress={progress} sessionId={session.id} />}
          {delay && (
            <p role="status" className="rounded-md bg-warning/10 px-3 py-2 text-xs text-warning">
              本场 {delay}
            </p>
          )}
          {!rows?.length ? (
            <p className="text-sm text-secondary">本场暂无处理任务。</p>
          ) : (
            <section className="space-y-2">
              <h3 className="text-sm font-semibold">本场任务状态</h3>
              <ul aria-label="本场任务状态" className="space-y-2">
                {rows.map((row) => (
                  <StageCard key={row.kind} sessionId={session.id} row={row} />
                ))}
              </ul>
            </section>
          )}
          {progress && (
            <section className="space-y-1 rounded-lg border border-border bg-surface-muted/40 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">下播整场总结</h3>
                <DialogClose asChild>
                  <Link
                    className="text-xs text-accent hover:underline"
                    to={sessionTasksHref(session.id, { kind: "live.summary" })}
                  >
                    查看任务
                  </Link>
                </DialogClose>
              </div>
              <p role="status" className="text-sm text-secondary">
                {(progress.summary_state === "WAITING" ||
                  progress.summary_state === "PROCESSING") && (
                  <Spinner className="mr-2 inline-block align-text-bottom text-accent" />
                )}
                {progress.summary_message}
              </p>
              {progress.task_id && (
                <DialogClose asChild>
                  <Link
                    className="text-xs text-accent hover:underline"
                    to={"/tasks/" + progress.task_id}
                  >
                    查看下播整场总结任务详情
                  </Link>
                </DialogClose>
              )}
            </section>
          )}
        </DialogBody>
        <DialogFooter>
          <DialogClose asChild>
            <Button>关闭</Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
