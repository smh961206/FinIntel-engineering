import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Activity } from "lucide-react";
import { Link } from "react-router-dom";
import { api, writeHeaders, type ApiSchemas } from "../../api/client";
import { taskStateLabels } from "../../components/taskStatus";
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
import { formatBeijingTime, newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";

type Request = ApiSchemas["LiveReprocessRequest"];
const stages: Record<Request["stage"], string> = {
  asr: "重新转写",
  correction: "重新校对",
  reading: "重新分段",
  timeline: "重建时间轴",
  summary: "重新生成总结",
};

export function LiveProcessing({ session }: { session: ApiSchemas["LiveSession"] }) {
  const client = useQueryClient();
  const { csrfToken } = useSession();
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
  if (!rows) return null;
  return (
    <Dialog
      onOpenChange={() => {
        if (!pending) operation.reset();
      }}
    >
      <DialogTrigger asChild>
        <Button title="处理进度与重新处理">
          <Activity aria-hidden />
          <span className="@max-[32rem]:sr-only">处理进度</span>
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle icon={Activity}>处理进度</DialogTitle>
        </DialogHeader>
        <DialogBody className="space-y-4">
          <DialogDescription>
            按阶段查看最近任务。历史异常包括已恢复的失败，重试只统计同一任务追加的执行次数。
          </DialogDescription>
          {rows.length === 0 ? (
            <p>本场暂无处理任务。</p>
          ) : (
            <ul className="divide-y rounded-lg border px-3">
              {rows.map((row) => (
                <li key={row.stage} className="space-y-1 py-2 text-xs text-secondary">
                  <div className="flex flex-wrap justify-between gap-2">
                    <strong className="text-sm text-ink">{row.stage}</strong>
                    <Link className="text-accent hover:underline" to={"/tasks/" + row.last_task_id}>
                      {Object.hasOwn(taskStateLabels, row.state)
                        ? taskStateLabels[row.state as keyof typeof taskStateLabels]
                        : row.state}{" "}
                      · 查看任务
                    </Link>
                  </div>
                  <div className="flex flex-wrap gap-x-3 tabular-nums">
                    <span>积压 {row.pending}</span>
                    <span>运行 {row.running}</span>
                    <span>重试 {row.retries}</span>
                    <span>历史异常 {row.failures}</span>
                  </div>
                  <p>最后更新 {formatBeijingTime(row.last_at)}</p>
                  {row.last_error && (
                    <p className="break-all text-warning">最近异常 {row.last_error}</p>
                  )}
                </li>
              ))}
            </ul>
          )}
          <div className="space-y-2">
            <h3 className="font-semibold">单独重新处理</h3>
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
                ? "仅限已下播且有可复用总结的场次。"
                : "将鼠标移到逐字稿时间上可查看分片序号。预览不会调用模型。"}
            </p>
            {preview && (
              <div className="space-y-1 rounded-md bg-surface-muted p-3 text-sm" role="status">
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
          </div>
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
