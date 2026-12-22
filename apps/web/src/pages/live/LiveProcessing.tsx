import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ListChecks } from "lucide-react";
import { Link } from "react-router-dom";
import { api, writeHeaders, type ApiSchemas } from "../../api/client";
import { TaskStatusBadge, taskStateLabels } from "../../components/taskStatus";
import { Button } from "../../components/ui/button";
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
import { Input } from "../../components/ui/input";
import { Select } from "../../components/ui/select";
import { cn, formatBeijingTime, newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";
import type { Task } from "../../api/tasks";
import { taskReasonLabel } from "../taskPresentation";
import { MediaCoverage } from "./MediaCoverage";
import { ReadingStatus } from "./ReadingStatus";
import { liveDelay } from "./sessionPresentation";

type Request = ApiSchemas["LiveReprocessRequest"];
type Stage = ApiSchemas["LiveStageHealth"];
const stages: Record<Request["stage"], string> = {
  asr: "重新转写",
  correction: "重新校对",
  reading: "重新分段",
  timeline: "重建时间轴",
  summary: "重新生成总结",
};

function knownState(state: string): state is Task["state"] {
  return Object.hasOwn(taskStateLabels, state);
}

function hasProcessingError(session: ApiSchemas["LiveSession"]) {
  return (
    !!session.task_groups?.some(
      (group) => group.state === "FAILED" || group.state === "PARTIAL_SUCCESS",
    ) ||
    !!session.stage_health?.some(
      (row) => row.state === "FAILED" || row.state === "PARTIAL_SUCCESS",
    ) ||
    session.analysis_progress?.summary_state === "FAILED"
  );
}

function StageCard({ row }: { row: Stage }) {
  const recovered = row.state === "SUCCESS" && !!row.last_error;
  const error = taskReasonLabel(row.last_error) ?? row.last_error;
  return (
    <li className="space-y-2 rounded-lg border border-border px-3 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong className="text-sm text-ink">{row.stage}</strong>
        <div className="flex items-center gap-2">
          {knownState(row.state) ? (
            <TaskStatusBadge state={row.state} />
          ) : (
            <span className="text-xs text-secondary">{row.state}</span>
          )}
          <Link className="text-xs text-accent hover:underline" to={"/tasks/" + row.last_task_id}>
            查看任务
          </Link>
        </div>
      </div>
      <dl className="grid grid-cols-4 gap-2 text-center text-xs">
        {(
          [
            ["积压", row.pending],
            ["运行", row.running],
            ["重试", row.retries],
            ["历史异常", row.failures],
          ] as const
        ).map(([label, value]) => (
          <div key={label} className="rounded-md bg-surface-muted px-1 py-1.5">
            <dt className="text-muted">{label}</dt>
            <dd className="mt-0.5 tabular-nums text-ink">{value}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs text-secondary">最后更新 {formatBeijingTime(row.last_at)}</p>
      {error && (
        <p
          className={cn("break-all text-xs", recovered ? "text-secondary" : "text-warning")}
          title={row.last_error ?? undefined}
        >
          {recovered ? "历史异常" : "最近异常"} {error}
        </p>
      )}
    </li>
  );
}

export function LiveProcessing({ session }: { session: ApiSchemas["LiveSession"] }) {
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const previewRef = useRef<HTMLDivElement>(null);
  const [stage, setStage] = useState<Request["stage"]>("asr");
  const [sequence, setSequence] = useState("");
  const whole = stage === "timeline" || stage === "summary";
  const operation = useMutation({
    retry: false,
    onSuccess: (result) => {
      if (result.task_id)
        void client.invalidateQueries({ queryKey: ["live", "detail", session.id] });
    },
    mutationFn: async (body: Request) => {
      const { data } = await api.POST("/live-sessions/{session_id}/reprocess", {
        params: {
          path: { session_id: session.id },
          header: writeHeaders(csrfToken, body.confirm ?? newIdempotencyKey()),
        },
        body,
      });
      if (!data) throw new Error("未取得处理回执，请先核对任务列表。");
      return data;
    },
  });
  const preview = operation.data;
  const pending = operation.isPending;
  const blocked = whole
    ? session.session_state !== "CLOSED"
    : !/^\d+$/.test(sequence) || !Number.isSafeInteger(Number(sequence));
  const rows = session.stage_health;
  const error = hasProcessingError(session);
  useEffect(() => {
    if (preview) previewRef.current?.scrollIntoView({ block: "nearest" });
  }, [preview]);
  if (!rows && !session.task_groups?.length && !liveDelay(session) && !session.analysis_progress)
    return null;
  return (
    <Dialog
      onOpenChange={() => {
        if (!pending) operation.reset();
      }}
    >
      <DialogTrigger asChild>
        <Button title="查看处理进度、覆盖率和重新处理">
          <ListChecks aria-hidden />
          <span className="@max-[32rem]:sr-only">处理进度</span>
          {error && (
            <span
              aria-hidden
              className="size-1.5 rounded-full bg-danger"
              data-testid="processing-error"
            />
          )}
        </Button>
      </DialogTrigger>
      <DialogContent variant="large">
        <DialogHeader>
          <DialogTitle icon={ListChecks}>处理进度</DialogTitle>
          <DialogDescription>
            按阶段查看最近任务。历史异常包括已恢复的失败，重试只统计同一任务追加的执行次数。
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-4">
          {session.analysis_progress && <MediaCoverage progress={session.analysis_progress} />}
          <ReadingStatus session={session} />
          {!rows?.length ? (
            <p className="text-sm text-secondary">本场暂无处理任务。</p>
          ) : (
            <ul className="space-y-2">
              {rows.map((row) => (
                <StageCard key={row.stage} row={row} />
              ))}
            </ul>
          )}
          <section className="space-y-2 rounded-lg border border-border p-3">
            <h3 className="text-sm font-semibold">单独重新处理</h3>
            <div className="flex flex-wrap items-end gap-2">
              <Select
                aria-label="处理阶段"
                value={stage}
                disabled={pending}
                onChange={(e) => {
                  operation.reset();
                  setStage(e.target.value as Request["stage"]);
                }}
              >
                {Object.entries(stages).map(([k, label]) => (
                  <option key={k} value={k}>
                    {label}
                  </option>
                ))}
              </Select>
              {!whole && (
                <label className="min-w-28 flex-1 text-xs text-secondary">
                  分片序号（从 0 开始）
                  <Input
                    inputMode="numeric"
                    value={sequence}
                    disabled={pending}
                    aria-invalid={sequence !== "" && blocked}
                    onChange={(e) => {
                      operation.reset();
                      setSequence(e.target.value);
                    }}
                  />
                </label>
              )}
            </div>
            <p className="text-xs text-secondary">
              {whole
                ? session.session_state === "CLOSED"
                  ? "仅重建本场时间轴或总结，预览不会调用模型。"
                  : "时间轴和总结需在本场结束后才能重新处理。"
                : "将鼠标移到逐字稿时间上可查看分片序号。预览不会调用模型。"}
            </p>
            {preview && (
              <div
                ref={previewRef}
                className="space-y-1 rounded-md bg-surface-muted p-3 text-sm"
                role="status"
              >
                <strong>{preview.scope}</strong>
                <p>{preview.impact}</p>
                <p>{preview.cost}</p>
                {preview.task_id && (
                  <Link className="text-accent underline" to={"/tasks/" + preview.task_id}>
                    已受理，查看新任务
                  </Link>
                )}
              </div>
            )}
            {operation.isError && (
              <p role="alert" className="text-sm text-danger">
                {operation.error.message}
              </p>
            )}
          </section>
        </DialogBody>
        <DialogFooter>
          <DialogClose asChild>
            <Button disabled={pending}>关闭</Button>
          </DialogClose>
          {!preview?.task_id && (
            <Button
              variant="primary"
              disabled={blocked || pending}
              onClick={() =>
                operation.mutate({
                  stage,
                  sequence: whole ? null : Number(sequence),
                  confirm: preview?.digest ?? null,
                })
              }
            >
              {pending ? "处理中…" : preview ? "确认" + stages[stage] : "预览处理范围"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
