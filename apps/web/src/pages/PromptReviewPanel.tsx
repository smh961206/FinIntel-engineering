import { SummaryHistory } from "./SummaryHistory";
import { PanelHeading } from "../components/PanelHeader";
import { Pagination } from "../components/Pagination";
import { usePagination } from "../lib/usePagination";
import { formatMoney } from "../lib/utils";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  ChevronDown,
  FilePenLine,
  GitCompareArrows,
  History,
  RotateCcw,
  Send,
  Tag,
} from "lucide-react";
import {
  listPromptTests,
  publishPrompt,
  rollbackPrompt,
  type PromptReview,
  type PromptReviewSide,
  type PromptTemplate,
  type PromptVersion,
} from "../api/prompts";
import { PromptTestDialog } from "./PromptTestDialog";
import { ReadFailure } from "../components/ReadFailure";
import { Badge, StatusBadge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
} from "../components/ui/dialog";
import { Input } from "../components/ui/input";

import { InlineLoading } from "../components/ui/skeleton";
import { formatBeijingTime, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";

const testKey = (id: string) => ["prompt-tests", id] as const;
const terminal = new Set(["SUCCESS", "FAILED", "CANCELLED", "PARTIAL_SUCCESS"]);
const stateText: Record<string, string> = {
  QUEUED: "排队中",
  RUNNING: "评测中",
  SUCCESS: "通过校验",
  FAILED: "评测失败",
  CANCELLED: "已取消",
  PARTIAL_SUCCESS: "部分通过",
  WAITING_BUDGET: "预算等待",
  RETRY_WAITING: "等待重试",
  WAITING_AUTH: "等待授权",
};

function Side({ candidate = false, side }: { candidate?: boolean; side: PromptReviewSide }) {
  return (
    <div className="min-w-0 rounded-md border border-border p-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <PanelHeading as="h4" icon={candidate ? FilePenLine : Tag} className="text-ink">
          {candidate ? "候选版本 B" : "发布基线 A"}
        </PanelHeading>
        <StatusBadge tone={side.valid ? "success" : "danger"}>
          {side.valid ? "校验通过" : "校验失败"}
        </StatusBadge>
      </div>
      <p className="text-xs text-secondary break-words">
        {side.model} · {side.elapsed_ms} ms
        {side.cost_cny !== null ? ` · ${formatMoney(side.cost_cny, "CNY")}` : ""}
        {side.cost_unknown ? " · 费用待对账" : ""}
      </p>
      {side.input_tokens !== null && (
        <p className="text-xs text-secondary">
          输入 {side.input_tokens} / 输出 {side.output_tokens ?? 0} tokens
        </p>
      )}
      {side.reason && <p className="text-sm text-danger break-words">{side.reason}</p>}
      {side.output && (
        <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded bg-surface-muted p-2 text-xs leading-5">
          {JSON.stringify(side.output, null, 2)}
        </pre>
      )}
    </div>
  );
}

function ReviewList({
  rows,
  version,
  revisions,
  evidence,
  tasks,
  created,
  focusedTaskId,
}: {
  rows: PromptReview[];
  version: PromptVersion;
  revisions: ReadonlyMap<string, number>;
  evidence: ReadonlySet<string>;
  tasks: ReadonlyMap<string, PromptTemplate>;
  created: string | null;
  focusedTaskId: string | null;
}) {
  const pagination = usePagination(rows, "prompt.reviews.page", version.id + (created ?? ""), 10);
  function revision(id: string) {
    const number = revisions.get(id);
    return number ? `V${number}` : "#" + id.slice(0, 8);
  }
  if (!rows.length) return <p className="py-6 text-center text-sm text-secondary">暂无评测记录</p>;
  return (
    <div className="divide-y divide-border">
      {pagination.items.map((row) => (
        <details
          key={row.id}
          id={`review-${row.id}`}
          className="group scroll-mt-4 py-3"
          open={row.id === created || row.id === focusedTaskId}
        >
          <summary className="flex cursor-pointer list-none items-center gap-2 rounded-sm text-sm [&::-webkit-details-marker]:hidden">
            <StatusBadge
              className="shrink-0"
              tone={
                row.state === "SUCCESS" ? "success" : row.state === "FAILED" ? "danger" : "neutral"
              }
            >
              {stateText[row.state] ?? row.state}
            </StatusBadge>
            <div className="min-w-0 flex-1 space-y-1">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <span title={row.task_code}>{tasks.get(row.task_code)?.name ?? row.task_code}</span>
                {row.summary_phase && <Badge>{row.summary_phase}</Badge>}
                {version.state === "draft" && evidence.has(row.id) && (
                  <Badge className="text-accent">随发布提交</Badge>
                )}
              </div>
              <div className="flex flex-wrap gap-x-3 text-xs text-secondary">
                <span>
                  {revision(row.baseline_version_id)} → {revision(row.candidate_version_id)}
                </span>
                <span>{row.mode === "provider" ? "真实模型" : "离线回放"}</span>
                <span>{formatBeijingTime(row.created_at)}</span>
              </div>
            </div>
            <ChevronDown className="size-4 shrink-0 text-secondary group-open:rotate-180" />
          </summary>
          {row.reason && <p className="mt-2 break-words text-xs text-secondary">{row.reason}</p>}
          <p className="mt-2 text-xs">
            <Link className="text-accent hover:underline" to={"/tasks/" + row.id}>
              查看任务
            </Link>
            <span className="ml-2 font-mono tabular-nums text-muted" title={row.id}>
              #{row.id.slice(0, 8)}
            </span>
          </p>
          {row.result ? (
            <div className="mt-3 grid gap-2 @xl:grid-cols-2">
              <Side side={row.result.baseline} />
              <Side candidate side={row.result.candidate} />
            </div>
          ) : (
            <p className="mt-2 break-words text-xs text-secondary">评测尚未完成</p>
          )}
        </details>
      ))}

      <Pagination {...pagination.controls} />
    </div>
  );
}

export function PromptReviewPanel({
  section,
  templates,
  template,
  version,
  history,
  onSelect,
  onShowHistory,
  onChanged,
  focusedTaskId = null,
}: {
  section: "review" | "history";
  templates: PromptTemplate[];
  template: PromptTemplate;
  version: PromptVersion;
  history: PromptVersion[];
  onSelect: (id: string) => void;
  onShowHistory: () => void;
  onChanged: () => void;
  focusedTaskId?: string | null;
}) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const releaseRequest = useRef<{ fingerprint: string; key: string } | null>(null);
  const [created, setCreated] = useState<string | null>(null);
  const taskOptions = templates.filter((item) => item.integration !== "shared");
  const tasks = new Map(taskOptions.map((item) => [item.key, item]));
  const revisions = new Map(history.map((item) => [item.id, item.revision]));
  const draft = history.find((item) => item.state === "draft");
  const publishedId = template.published_version_id;
  const publishedRevision = publishedId && revisions.get(publishedId);
  const baseline = publishedRevision ? `V${publishedRevision}` : "当前发布版";
  const published = version.state === "published";
  const [confirmation, setConfirmation] = useState<"publish" | "rollback" | null>(null);
  const [reason, setReason] = useState("");
  const tests = useQuery({
    queryKey: testKey(template.id),
    queryFn: ({ signal }) => listPromptTests(template.id, signal),
    refetchInterval: (query) =>
      query.state.data?.items.some((row) => !terminal.has(row.state)) ? 2000 : false,
  });
  const required =
    template.integration === "shared"
      ? taskOptions.filter((item) => item.integration !== "planned").map((item) => item.key)
      : [template.key];
  const matching = (tests.data?.items ?? []).filter((item) => {
    const result = item.result;
    if (
      item.candidate_version_id !== version.id ||
      item.baseline_version_id !== publishedId ||
      item.state !== "SUCCESS" ||
      !result?.safe_to_review ||
      result.mode !== item.mode ||
      !required.includes(item.task_code)
    )
      return false;
    if (tasks.get(item.task_code)?.integration !== "pilot") return true;
    return (
      item.mode === "provider" &&
      [result.baseline, result.candidate].every((side) => side.agent_run_id && !side.cost_unknown)
    );
  });
  const evidence = new Set(matching.map((item) => item.id));
  const outstanding = required.filter((key) => !matching.some((item) => item.task_code === key));
  const canPublish =
    version.state === "draft" &&
    tests.isSuccess &&
    required.length > 0 &&
    outstanding.length === 0 &&
    !!template.published_version_id;
  const release = useMutation({
    mutationFn: () => {
      if (confirmation === "publish" && !canPublish) throw new Error("评测状态已变化，请重新核对");
      if (!template.published_version_id || !reason.trim()) throw new Error("请填写确认说明");
      const base = { expected_published_version_id: template.published_version_id };
      const fingerprint = JSON.stringify({
        confirmation,
        base,
        reason,
        tests: [...evidence],
      });
      if (releaseRequest.current?.fingerprint !== fingerprint)
        releaseRequest.current = { fingerprint, key: newIdempotencyKey() };
      const key = releaseRequest.current.key;
      return confirmation === "publish"
        ? publishPrompt(
            version,
            { ...base, test_task_ids: [...evidence], review_note: reason },
            csrfToken,
            key,
          )
        : rollbackPrompt(version, { ...base, reason }, csrfToken, key);
    },
    onSuccess: async () => {
      releaseRequest.current = null;
      setConfirmation(null);
      setReason("");
      await client.invalidateQueries({ queryKey: ["prompts"] });
      await client.invalidateQueries({ queryKey: ["prompt-version"] });
      onChanged();
    },
  });

  const currentTests =
    tests.data?.items.filter((item) => item.candidate_version_id === version.id) ?? [];
  const pending = currentTests.find(
    (item) => item.baseline_version_id === publishedId && !terminal.has(item.state),
  );
  function guidance() {
    if (!publishedId) return "缺少发布基线，暂时无法评测、发布或回滚。";
    if (published)
      return draft
        ? `草稿 V${draft.revision} 待评测，切换到草稿后可对比当前发布版。`
        : "修改正文并保存草稿后，即可与当前版本进行 A/B 评测。";
    if (version.state === "retired")
      return "可与当前发布版对比评测。回滚会创建新版本，保留历史记录。";
    if (tests.isPending) return "正在读取评测记录…";
    if (tests.isError) return "无法确认评测结果，请重试读取评测记录。";
    if (canPublish) return "请核对标有「随发布提交」的评测结果，再确认发布。";
    if (pending) return `评测任务${stateText[pending.state] ?? pending.state}，结果将自动更新。`;
    if (currentTests.length && currentTests.every((row) => row.baseline_version_id !== publishedId))
      return "发布基线已变化，请重新评测。";
    if (template.integration === "shared")
      return "待评测场景：" + outstanding.map((code) => tasks.get(code)?.name ?? code).join("、");
    return template.integration === "pilot"
      ? "发布前需通过真实模型评测，再由你确认。"
      : "发布前需通过离线回放校验，再由你确认。";
  }
  return (
    <div className="p-4">
      {section === "history" ? (
        <>
          {template.key === "PT-010" && <SummaryHistory id={template.id} />}
          <PanelHeading as="h3" icon={History} className="pb-2 text-sm">
            评测历史
          </PanelHeading>
          {tests.isPending ? (
            <InlineLoading label="读取评测记录" />
          ) : tests.isError ? (
            <ReadFailure name="评测记录" retry={() => void tests.refetch()} />
          ) : (
            <ReviewList
              rows={tests.data.items}
              version={version}
              tasks={tasks}
              revisions={revisions}
              evidence={evidence}
              created={created}
              focusedTaskId={focusedTaskId}
            />
          )}
        </>
      ) : (
        <>
          {published && !draft ? (
            <p className="py-8 text-center text-sm text-secondary" role="status">
              {guidance()}
            </p>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-4">
              <div className="min-w-0 flex-auto space-y-1">
                {!published && (
                  <PanelHeading as="h3" icon={GitCompareArrows} className="text-sm">
                    <span>
                      {publishedId && (
                        <span className="font-normal text-secondary">{baseline} → </span>
                      )}
                      {version.state === "draft" ? "草稿" : "历史版本"} V{version.revision}
                    </span>
                  </PanelHeading>
                )}
                <p role="status" className="text-xs leading-5 text-secondary">
                  {guidance()}
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                {published && draft && (
                  <Button variant="primary" onClick={() => onSelect(draft.id)}>
                    切换到草稿 V{draft.revision}
                  </Button>
                )}
                {!published && publishedId && (
                  <PromptTestDialog
                    key={publishedId}
                    template={template}
                    version={version}
                    taskOptions={taskOptions}
                    primary={!canPublish}
                    baseline={baseline}
                    onCreated={async (id) => {
                      setCreated(id);
                      await client.invalidateQueries({ queryKey: testKey(template.id) });
                    }}
                  />
                )}
                {tests.isSuccess && currentTests.length > 0 && (
                  <Button onClick={onShowHistory}>查看评测历史</Button>
                )}
                {canPublish && (
                  <Button
                    variant="primary"
                    disabled={release.isPending}
                    onClick={() => {
                      release.reset();
                      setConfirmation("publish");
                    }}
                  >
                    <Send /> 确认发布
                  </Button>
                )}
                {version.state === "retired" && (
                  <Button
                    disabled={!template.published_version_id || release.isPending}
                    onClick={() => {
                      release.reset();
                      setConfirmation("rollback");
                    }}
                  >
                    <RotateCcw /> 回滚至此版本
                  </Button>
                )}
              </div>
            </div>
          )}
          {release.isError && !confirmation && (
            <p role="alert" className="text-sm text-danger">
              {release.error.message}
            </p>
          )}
        </>
      )}
      <Dialog
        open={confirmation !== null}
        onOpenChange={(open) => {
          if (!open && !release.isPending) setConfirmation(null);
        }}
      >
        <DialogContent variant="form">
          <DialogHeader>
            <DialogTitle icon={confirmation === "publish" ? Send : RotateCcw}>
              {confirmation === "publish" ? "确认发布提示词" : "确认回滚历史版本"}
            </DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              {confirmation === "publish"
                ? `确认已核对样本输出质量及安全约束。发布后，新任务将使用 V${version.revision}，已启动的任务不受影响。`
                : `使用 V${version.revision} 的正文创建新发布版本，保留历史记录。已启动的任务不受影响。`}
            </DialogDescription>
            <label className="block space-y-1 text-sm">
              <span>人工确认说明</span>
              <Input
                aria-label="人工确认说明"
                value={reason}
                maxLength={500}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            {release.isError && (
              <p role="alert" className="text-sm text-danger">
                {release.error.message}
              </p>
            )}
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button disabled={release.isPending}>取消</Button>
            </DialogClose>
            <Button
              variant="primary"
              disabled={!reason.trim()}
              loading={release.isPending}
              onClick={() => release.mutate()}
            >
              {confirmation === "publish" ? "发布" : "确认回滚"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
