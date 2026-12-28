import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { RotateCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { isProblemError, type ApiSchemas } from "../../api/client";
import { getTranscript } from "../../api/live";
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
import { Select } from "../../components/ui/select";
import { useSession } from "../../session/SessionProvider";
import { liveTaskHref } from "../taskPresentation";
import { offset } from "./playbackTime";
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
  const [stage, setStage] = useState<Request["stage"]>(summary ? "summary" : "timeline");
  const [selected, setSelected] = useState("");
  const whole = stage === "summary" || stage === "timeline";
  const pages = useInfiniteQuery({
    queryKey: ["documents", session.content_id, "transcript"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => getTranscript(session.content_id, pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
    enabled: !whole,
  });
  // 现有单阶段契约只接受第一部分内的原始分片编号，拒绝其他部分的同号分片。
  const rows = pages.isSuccess
    ? pages.data.pages.flatMap((p) => p.items).filter((row) => row.part_no === 1)
    : [];
  const segment = rows.find((row) => row.id === selected);
  const next = pages.data?.pages.at(-1)?.next_cursor;
  const repeat = !!next && pages.data?.pageParams.includes(next);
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
    <DialogContent variant="form">
      <DialogHeader>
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
        <DialogDescription className="wrap-anywhere">
          {liveTitle(session)} · #{session.id.slice(0, 8)}
        </DialogDescription>
      </DialogHeader>
      <DialogBody className="space-y-4 text-sm">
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
            {summary ? (
              <p role="status">
                {pending ? "正在核对处理范围和费用…" : "预览不会调用模型或创建任务。"}
              </p>
            ) : (
              <>
                <label className="grid gap-2">
                  处理阶段
                  <Select
                    className="w-full"
                    value={stage}
                    disabled={pending}
                    onChange={(event) => {
                      const value = event.target.value;
                      if (value !== "summary" && Object.hasOwn(stages, value)) {
                        setStage(value as Request["stage"]);
                        setSelected("");
                        request.reset();
                      }
                    }}
                  >
                    {Object.entries(stages)
                      .filter(([value]) => value !== "summary")
                      .map(([value, label]) => (
                        <option key={value} value={value}>
                          {label}
                        </option>
                      ))}
                  </Select>
                </label>
                {!whole && (
                  <div className="space-y-2">
                    <label className="grid gap-2">
                      起始分片
                      <Select
                        className="w-full"
                        disabled={pending || !rows.length}
                        value={selected}
                        onChange={(e) => {
                          setSelected(e.target.value);
                          request.reset();
                        }}
                      >
                        <option value="">
                          {pages.isPending ? "读取中…" : "按原始时间选择分片"}
                        </option>
                        {rows.map((row) => (
                          <option key={row.id} value={row.id}>
                            #{row.sequence_no} · {offset(row.start_ms, true)} –{" "}
                            {offset(row.end_ms, true)}
                          </option>
                        ))}
                      </Select>
                    </label>
                    {pages.isError || repeat ? (
                      <Button
                        size="compact"
                        loading={pages.isFetching}
                        onClick={() => void pages.refetch()}
                      >
                        重新读取分片
                      </Button>
                    ) : pages.hasNextPage ? (
                      <Button
                        size="compact"
                        disabled={pending}
                        loading={pages.isFetching}
                        onClick={() => void pages.fetchNextPage()}
                      >
                        加载更多分片
                      </Button>
                    ) : !pages.isPending && !rows.length ? (
                      <p role="status">没有可供选择的第一部分分片。</p>
                    ) : null}
                  </div>
                )}
                <p className="text-xs leading-5 text-secondary">
                  {whole ? "作用于整场直播。" : "仅支持第一部分的原始分片，实际范围以预览为准。"}
                  预览不调用模型，也不会创建任务。
                </p>
              </>
            )}
            {request.isError && (
              <p role="alert" className="text-danger">
                {problem && problem.status < 500 ? problem.message : "预览未完成，请重新核对。"}
                {confirmation ? " 请重新预览后再确认。" : ""}
              </p>
            )}
          </>
        )}
      </DialogBody>
      <DialogFooter>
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
