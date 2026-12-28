import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AudioLines, ListTree, RotateCw, SpellCheck, TextAlignStart } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { isProblemError, type ApiSchemas } from "../../api/client";
import { reprocessStage } from "../../api/liveReprocess";
import { queryKeys } from "../../api/queryKeys";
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
import { SearchInput } from "../../components/ui/search-input";
import { useSession } from "../../session/SessionProvider";
import { liveTaskHref } from "../taskPresentation";
import { ReprocessSegments } from "./ReprocessSegments";
import { segmentRange, useReprocessSegments } from "./useReprocessSegments";
import { readSessionFilter, sessionTasksHref } from "./sessionTasks";
import { sessionTasksActive } from "./stageStatus";
import { summaryBusy } from "./summaryState";
import { liveTitle } from "./sessionTitle";

type Session = ApiSchemas["LiveSession"];
type Request = ApiSchemas["LiveReprocessRequest"];
const stages = {
  summary: "整场总结",
  timeline: "重建时间轴",
  asr: "音频转写",
  correction: "智能校对",
  reading: "分句分段",
} satisfies Record<Request["stage"], string>;

const choices = [
  ["asr", "转写", AudioLines],
  ["correction", "校对", SpellCheck],
  ["reading", "分段", TextAlignStart],
  ["timeline", "时间轴", ListTree],
] as const;

type Mode = "summary" | "stages";

export function LiveReprocess({ session, mode }: { session: Session; mode: Mode }) {
  const [open, setOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const summary = mode === "summary";
  const busy =
    sessionTasksActive(session) ||
    summaryBusy(session.analysis_progress) ||
    session.stage_health?.some((row) => row.pending > 0) ||
    session.task_groups?.some((group) => ["QUEUED", "RETRY_WAITING"].includes(group.state));
  // 提交成功会立即刷新进度，不能在用户看到回执前销毁对话框。
  if (busy && !open) return null;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!submitting) setOpen(next);
      }}
    >
      <DialogTrigger asChild>
        <Button
          title={summary ? "预览重新生成总结的影响和费用" : "先预览范围和费用，再决定是否重新处理"}
          variant={summary ? "ghost" : "secondary"}
          size={summary ? "compact" : "default"}
        >
          <RotateCw aria-hidden />
          {summary ? "重新生成总结" : "重新处理"}
        </Button>
      </DialogTrigger>
      {open && (
        <ReprocessForm
          key={session.id}
          session={session}
          mode={mode}
          busy={!!busy}
          setSubmitting={setSubmitting}
        />
      )}
    </Dialog>
  );
}

function ReprocessForm({
  mode,
  busy,
  session,
  setSubmitting,
}: {
  mode: Mode;
  busy: boolean;
  session: Session;
  setSubmitting: (value: boolean) => void;
}) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const summary = mode === "summary";
  const group = useId();
  const [stage, setStage] = useState<Request["stage"]>(summary ? "summary" : "asr");
  const whole = stage === "summary" || stage === "timeline";
  const request = useMutation({
    mutationFn: (body: Request) => reprocessStage(session.id, csrfToken, body),
    retry: false,
    networkMode: "always",
    onSettled: () => setSubmitting(false),
    onSuccess: (result) => {
      if (result.task_id) {
        void client.invalidateQueries({ queryKey: queryKeys.tasks });
        void client.invalidateQueries({ queryKey: ["live", "detail", session.id] });
      }
    },
  });
  const problem = isProblemError(request.error) ? request.error : null;
  const uncertain =
    request.isError && request.variables.confirm && (!problem || problem.status >= 500);
  const blocked =
    session.recording_validation_state === "PENDING"
      ? "录像仍在核验，请等待核验完成。"
      : session.analysis_progress?.summary_wait_reason === "RECONCILE" ||
          session.stage_health?.some((row) => row.reconciling > 0)
        ? "本场有待对账的调用，请先核对费用。"
        : busy
          ? "本场仍有任务在处理，请等待完成。"
          : !csrfToken
            ? "请重新登录后再操作。"
            : null;
  // 只在用户打开总结对话框时预览一次。失败、条件变化和提交均由用户明确操作。
  const opened = useRef(false);
  const { mutate } = request;
  useEffect(() => {
    if (opened.current) return;
    opened.current = true;
    if (summary && !blocked) mutate({ stage: "summary" });
  }, [summary, blocked, mutate]);
  const result = request.data;
  const task = readSessionFilter(result?.task_id ?? null);
  const receiptInvalid = !!result?.task_id && !task;
  const pending = request.isPending;
  const confirmation = !!request.variables?.confirm;
  const locked = !!(uncertain || receiptInvalid || task || (pending && confirmation));
  const preview = result && !result.task_id && !blocked ? result : null;
  const editing = !summary && !blocked && !preview && !locked;
  const picking = editing && !whole;
  const picker = useReprocessSegments(session.content_id, stage, picking && !pending);
  const { segment } = picker;
  function submit() {
    if (pending || locked || blocked || (!whole && !segment && !preview)) return;
    if (preview && request.variables) {
      setSubmitting(true);
      request.mutate({ ...request.variables, confirm: preview.digest });
    } else {
      request.mutate(whole ? { stage } : { stage, sequence: segment?.sequence_no ?? null });
    }
  }
  return (
    <DialogContent
      variant={editing ? "regular" : "form"}
      className={picking ? "h-[var(--cap)]" : undefined}
    >
      <DialogHeader className={editing ? "pl-4 pr-12 py-3 sm:pl-5" : undefined}>
        <DialogTitle icon={RotateCw}>
          {task
            ? "已受理"
            : pending && confirmation
              ? "正在提交"
              : summary
                ? "重新生成总结"
                : preview
                  ? "确认处理范围"
                  : "重新处理"}
        </DialogTitle>
        <DialogDescription className="line-clamp-2 wrap-anywhere">
          {liveTitle(session)} · #{session.id.slice(0, 8)}
        </DialogDescription>
      </DialogHeader>
      {editing && (
        <fieldset disabled={pending} className="min-w-0 shrink-0 space-y-3 px-4 pt-3 sm:px-5">
          <div
            role="radiogroup"
            aria-label="处理阶段"
            className="grid grid-cols-4 gap-1 rounded-lg bg-surface-muted p-1"
          >
            {choices.map(([id, label, Icon]) => (
              <label
                key={id}
                className="relative flex min-h-9 cursor-pointer items-center justify-center gap-1.5 rounded-control text-sm font-medium text-secondary hover:text-ink has-checked:bg-surface has-checked:text-accent has-checked:shadow-sm has-focus-visible:ring-2 has-focus-visible:ring-accent pointer-coarse:min-h-11"
              >
                <input
                  className="sr-only"
                  type="radio"
                  name={group}
                  aria-label={stages[id]}
                  disabled={pending}
                  checked={stage === id}
                  onChange={() => {
                    if (
                      id === "timeline" ||
                      (id === "correction" && !segment?.corrected_version_id)
                    )
                      picker.search(id === "timeline" ? "" : picker.query);
                    setStage(id);
                    request.reset();
                  }}
                />
                <Icon aria-hidden className="hidden size-4 sm:block" />
                {label}
              </label>
            ))}
          </div>
          {picking && (
            <SearchInput
              type="search"
              label="搜索分片"
              placeholder="关键词、时间 12:30 或 #编号"
              value={picker.query}
              onChange={(value) => {
                picker.search(value);
                if (request.isError) request.reset();
              }}
            />
          )}
        </fieldset>
      )}
      <DialogBody
        key={preview ? "preview" : whole ? "whole" : request.isError ? "error" : "segments"}
        className="space-y-3 px-4 py-3 text-sm sm:px-5"
        onScroll={(event) => {
          const el = event.currentTarget;
          if (
            picking &&
            !pending &&
            !picker.term &&
            picker.more &&
            !picker.isFetching &&
            el.scrollHeight - el.clientHeight - el.scrollTop < 140
          )
            void picker.fetchNextPage({ cancelRefetch: false });
        }}
      >
        {task ? (
          <p role="status">已受理「{stages[stage]}」，可在任务中查看进度和实际费用。</p>
        ) : uncertain || receiptInvalid ? (
          <p role="alert">提交结果尚未核实。请先查看本场任务，避免重复提交。</p>
        ) : blocked ? (
          <p role="alert">{blocked}</p>
        ) : pending && confirmation ? (
          <p role="status">正在核对版本和处理范围，请稍候。</p>
        ) : preview ? (
          <>
            {!whole && segment && (
              <p className="rounded-control bg-accent-soft px-3 py-2 text-sm font-medium tabular-nums text-accent">
                所选分片 #{segment.sequence_no} · {segmentRange(segment)}
              </p>
            )}
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-3 leading-6" aria-live="polite">
              {(
                [
                  ["阶段", stages[stage]],
                  ["处理范围", preview.scope],
                  ["复用与影响", preview.impact],
                  ["费用", preview.cost],
                ] as const
              ).map(([label, value]) => (
                <div key={label} className="contents">
                  <dt className="text-secondary">{label}</dt>
                  <dd className="min-w-0 wrap-anywhere">{value}</dd>
                </div>
              ))}
            </dl>
            <p className="rounded-control bg-surface-muted p-3 text-xs leading-5 text-secondary">
              沿用服务端核验的原配置。确认后创建关联任务，若输入或配置已变化，需要重新预览。
            </p>
          </>
        ) : (
          <>
            {request.isError && (
              <p role="alert" className="text-danger">
                {problem && problem.status < 500 ? problem.message : "预览未完成，请重新核对。"}
                {confirmation ? " 请重新预览后再确认。" : ""}
              </p>
            )}
            {summary ? (
              <p role="status">
                {pending ? "正在核对处理范围和费用…" : "预览不会调用模型或创建任务。"}
              </p>
            ) : whole ? (
              <p className="py-3 text-secondary">重建整场时间轴，无需选择分片。</p>
            ) : (
              <ReprocessSegments
                picker={picker}
                stage={stage}
                disabled={pending}
                onSelect={(id) => {
                  picker.setSelected(id);
                  request.reset();
                }}
              />
            )}
          </>
        )}
      </DialogBody>
      <DialogFooter className="px-4 sm:px-5">
        {editing && (
          <div className="mr-auto w-full text-xs leading-5 text-secondary sm:w-auto">
            {picking && (
              <p className="font-medium tabular-nums text-ink" role="status">
                {segment
                  ? "已选 #" + String(segment.sequence_no) + " · " + segmentRange(segment)
                  : "请选择一个分片"}
              </p>
            )}
            {stage === "reading"
              ? "分段会涉及相邻内容，范围以预览为准。"
              : "预览不调用模型，确认后才提交。"}
          </div>
        )}
        <DialogClose asChild>
          <Button disabled={pending && confirmation}>{locked || blocked ? "关闭" : "取消"}</Button>
        </DialogClose>
        {task ? (
          <Button asChild variant="primary">
            <Link to={liveTaskHref(task, session.id)}>查看任务</Link>
          </Button>
        ) : uncertain || receiptInvalid ? (
          <Button asChild>
            <Link to={sessionTasksHref(session.id)}>查看本场任务</Link>
          </Button>
        ) : (
          !blocked && (
            <>
              {preview && !summary && (
                <Button disabled={pending} onClick={() => request.reset()}>
                  修改范围
                </Button>
              )}
              <Button
                variant="primary"
                disabled={pending || (!whole && !segment && !preview)}
                loading={pending}
                loadingLabel={confirmation ? "提交中" : "核对中"}
                onClick={submit}
              >
                {preview
                  ? summary
                    ? "确认重新生成"
                    : stage === "timeline"
                      ? "确认重建"
                      : "确认并提交"
                  : "预览影响和费用"}
              </Button>
            </>
          )
        )}
      </DialogFooter>
    </DialogContent>
  );
}
