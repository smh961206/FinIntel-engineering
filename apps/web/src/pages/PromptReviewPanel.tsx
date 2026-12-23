import { PanelHeading } from "../components/PanelHeader";
import { Pagination } from "../components/Pagination";
import { usePagination } from "../lib/usePagination";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowUpRight, History, RotateCcw, Send } from "lucide-react";
import {
  listPromptTests,
  publishPrompt,
  rollbackPrompt,
  type PromptReview,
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
import { cn, formatBeijingTime, newIdempotencyKey } from "../lib/utils";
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
  const focused = focusedTaskId ? rows.find((row) => row.id === focusedTaskId) : undefined;
  const ordered = focused ? [focused, ...rows.filter((row) => row.id !== focused.id)] : rows;
  const pagination = usePagination(
    ordered,
    "prompt.reviews.page",
    `${version.id}:${created ?? ""}:${focusedTaskId ?? ""}`,
    10,
  );
  function revision(id: string) {
    const number = revisions.get(id);
    return number ? `V${number}` : "#" + id.slice(0, 8);
  }
  if (!rows.length) return <p className="py-6 text-center text-sm text-secondary">暂无评测记录</p>;
  return (
    <div>
      <ul aria-label="评测记录" className="divide-y divide-border">
        {pagination.items.map((row) => {
          const highlighted = row.id === created || row.id === focusedTaskId;
          const name = tasks.get(row.task_code)?.name ?? row.task_code;
          return (
            <li
              key={row.id}
              id={`review-${row.id}`}
              aria-current={highlighted ? "true" : undefined}
              className="scroll-mt-4"
            >
              <Link
                to={"/tasks/" + row.id}
                title="在任务详情查看完整评测结果"
                className={cn(
                  "group flex min-w-0 items-start gap-3 rounded-md px-2 py-3 text-sm transition-colors hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent",
                  highlighted && "bg-accent/5",
                )}
              >
                <StatusBadge
                  className="shrink-0"
                  tone={
                    row.state === "SUCCESS"
                      ? "success"
                      : row.state === "FAILED"
                        ? "danger"
                        : "neutral"
                  }
                >
                  {stateText[row.state] ?? row.state}
                </StatusBadge>
                <span className="min-w-0 flex-1 space-y-1">
                  <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="font-medium text-ink" title={row.task_code}>
                      {name}
                    </span>
                    {row.summary_phase && <Badge>{row.summary_phase}</Badge>}
                    {version.state === "draft" && evidence.has(row.id) && (
                      <Badge className="text-accent">随发布提交</Badge>
                    )}
                  </span>
                  <span className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-secondary tabular-nums">
                    <span>
                      {revision(row.baseline_version_id)} → {revision(row.candidate_version_id)}
                    </span>
                    <span>{row.mode === "provider" ? "真实模型" : "离线回放"}</span>
                    <span>{formatBeijingTime(row.created_at)}</span>
                  </span>
                </span>
                <span className="inline-flex shrink-0 items-center gap-1 self-center text-xs font-medium text-accent group-hover:underline">
                  查看任务
                  <ArrowUpRight aria-hidden className="size-3.5" />
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
      <Pagination {...pagination.controls} />
    </div>
  );
}

function usePromptReviewTests({
  templates,
  template,
  version,
  history,
  enabled = true,
}: {
  templates: PromptTemplate[];
  template: PromptTemplate;
  version: PromptVersion;
  history: PromptVersion[];
  enabled?: boolean;
}) {
  const taskOptions = templates.filter((item) => item.integration !== "shared");
  const tasks = new Map(taskOptions.map((item) => [item.key, item]));
  const revisions = new Map(history.map((item) => [item.id, item.revision]));
  const draft = history.find((item) => item.state === "draft");
  const publishedId = template.published_version_id;
  const publishedRevision = publishedId && revisions.get(publishedId);
  const baseline = publishedRevision ? `V${publishedRevision}` : "当前发布版";
  const published = version.state === "published";
  const tests = useQuery({
    queryKey: testKey(template.id),
    queryFn: ({ signal }) => listPromptTests(template.id, signal),
    enabled,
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
  const currentTests =
    tests.data?.items.filter((item) => item.candidate_version_id === version.id) ?? [];
  const pending = currentTests.find(
    (item) => item.baseline_version_id === publishedId && !terminal.has(item.state),
  );
  const canPublish =
    version.state === "draft" &&
    tests.isSuccess &&
    required.length > 0 &&
    outstanding.length === 0 &&
    !!publishedId;
  return {
    taskOptions,
    tasks,
    revisions,
    draft,
    publishedId,
    baseline,
    published,
    tests,
    tasksOutstanding: outstanding,
    evidence,
    pending,
    canPublish,
  };
}

export function PromptReviewHistory({
  templates,
  template,
  version,
  history,
  created = null,
  focusedTaskId = null,
}: {
  templates: PromptTemplate[];
  template: PromptTemplate;
  version: PromptVersion;
  history: PromptVersion[];
  created?: string | null;
  focusedTaskId?: string | null;
}) {
  const { tasks, revisions, tests, evidence, tasksOutstanding, pending, canPublish } =
    usePromptReviewTests({
      templates,
      template,
      version,
      history,
    });
  const evidenceText = (() => {
    if (version.state !== "draft" || !tests.isSuccess) return null;
    if (canPublish) return `发布证据已齐备，共 ${evidence.size} 条有效记录`;
    if (pending) {
      const name = tasks.get(pending.task_code)?.name ?? pending.task_code;
      return `${name}评测任务${stateText[pending.state] ?? pending.state}`;
    }
    if (tasksOutstanding.length) {
      return `尚缺：${tasksOutstanding.map((code) => tasks.get(code)?.name ?? code).join("、")}`;
    }
    return "尚无有效发布证据";
  })();
  return (
    <div id="prompt-review-history" className="scroll-mt-4 space-y-3 p-4">
      <div className="space-y-1">
        <PanelHeading as="h3" icon={History} className="text-sm">
          评测历史
        </PanelHeading>
        <p className="text-xs text-secondary">
          每条记录对应一个评测任务。这里只列发布证据与任务入口，完整 A/B 结果进入任务详情查看。
        </p>
      </div>
      {evidenceText && (
        <div className="rounded-md border border-border bg-surface-muted/60 px-3 py-2 text-xs">
          <p className="font-medium text-ink">当前草稿 V{version.revision} 的发布证据</p>
          <p
            role="status"
            className={cn(
              "mt-1 text-secondary",
              evidenceText.startsWith("发布证据已齐备") && "text-success",
            )}
          >
            {evidenceText}
          </p>
        </div>
      )}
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
    </div>
  );
}

export function PromptReviewActions({
  templates,
  template,
  version,
  history,
  editing,
  onCreated,
  onChanged,
}: {
  templates: PromptTemplate[];
  template: PromptTemplate;
  version: PromptVersion;
  history: PromptVersion[];
  editing: boolean;
  onCreated: (id: string) => Promise<void> | void;
  onChanged: () => void;
}) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const releaseRequest = useRef<{ fingerprint: string; key: string } | null>(null);
  const [confirmation, setConfirmation] = useState<"publish" | "rollback" | null>(null);
  const [reason, setReason] = useState("");
  const {
    taskOptions,
    tasks,
    draft,
    publishedId,
    baseline,
    published,
    tests,
    tasksOutstanding,
    evidence,
    pending,
    canPublish,
  } = usePromptReviewTests({
    templates,
    template,
    version,
    history,
    enabled: version.state === "draft",
  });
  const release = useMutation({
    mutationFn: () => {
      if (confirmation === "publish" && (!canPublish || editing))
        throw new Error("评测或编辑状态已变化，请重新核对");
      if (!publishedId || !reason.trim()) throw new Error("请填写确认说明");
      const base = { expected_published_version_id: publishedId };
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
  const reviewDisabledReason = editing
    ? "请先保存或放弃当前修改"
    : !publishedId
      ? "缺少发布基线"
      : published
        ? draft
          ? `请先从版本切换选择草稿 V${draft.revision}`
          : "请先编辑并保存草稿"
        : null;
  const status = tests.isError
    ? "无法确认评测结果"
    : canPublish
      ? "评测已通过，请核对后确认发布"
      : pending
        ? `评测任务${stateText[pending.state] ?? pending.state}`
        : template.integration === "shared" && tasksOutstanding.length
          ? `待评测：${tasksOutstanding.map((code) => tasks.get(code)?.name ?? code).join("、")}`
          : !published
            ? template.integration === "pilot"
              ? "发布前需通过真实模型评测"
              : "发布前需通过离线回放校验"
            : null;
  return (
    <>
      <PromptTestDialog
        key={publishedId}
        template={template}
        version={version}
        taskOptions={taskOptions}
        baseline={baseline}
        primary={!canPublish}
        disabled={!!reviewDisabledReason}
        disabledReason={reviewDisabledReason ?? undefined}
        onCreated={async (id) => {
          await client.invalidateQueries({ queryKey: testKey(template.id) });
          await onCreated(id);
        }}
      />
      {canPublish && !editing && (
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
          disabled={!publishedId || release.isPending || editing}
          title={editing ? "请先保存或放弃当前修改" : undefined}
          onClick={() => {
            release.reset();
            setConfirmation("rollback");
          }}
        >
          <RotateCcw /> 回滚至此版本
        </Button>
      )}
      {status && (
        <span className="hidden text-xs text-secondary @2xl:inline" role="status">
          {status}
        </span>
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
    </>
  );
}
