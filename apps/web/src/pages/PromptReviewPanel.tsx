import { Pagination } from "../components/Pagination";
import { usePagination } from "../lib/usePagination";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { FlaskConical, History, RotateCcw, Send } from "lucide-react";
import {
  listPrompts,
  listPromptRuns,
  listPromptSamples,
  listPromptTests,
  publishPrompt,
  rollbackPrompt,
  testPrompt,
  type PromptReview,
  type PromptReviewSide,
  type PromptTemplate,
  type PromptVersion,
} from "../api/prompts";
import type { ApiSchemas } from "../api/client";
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
import { Select } from "../components/ui/select";
import { InlineLoading } from "../components/ui/skeleton";
import { formatBeijingTime, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";

const textarea =
  "w-full resize-y rounded-md border border-border bg-surface px-3 py-2 font-mono text-xs leading-5 text-ink focus-visible:ring-2 focus-visible:ring-accent/50";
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

function objectJson(text: string): Record<string, unknown> {
  const parsed: unknown = JSON.parse(text);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
    throw new Error("请输入 JSON 对象");
  return parsed as Record<string, unknown>;
}

function Side({ label, side }: { label: string; side: PromptReviewSide }) {
  return (
    <div className="min-w-0 rounded-md border border-border p-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium text-ink">{label}</span>
        <StatusBadge tone={side.valid ? "success" : "danger"}>
          {side.valid ? "校验通过" : "校验失败"}
        </StatusBadge>
      </div>
      <p className="text-xs text-secondary break-words">
        {side.model} · {side.elapsed_ms} ms{side.cost_cny !== null ? ` · ¥${side.cost_cny}` : ""}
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
  candidate,
  tasks,
}: {
  rows: PromptReview[];
  candidate: string;
  tasks: ReadonlyMap<string, PromptTemplate>;
}) {
  const pagination = usePagination(rows, "prompt.reviews.page", candidate, 10);
  return (
    <div className="space-y-2">
      {pagination.items.map((row) => (
        <details
          key={row.id}
          className="rounded-md border border-border p-3"
          open={row.candidate_version_id === candidate && !!row.result}
        >
          <summary className="cursor-pointer flex flex-wrap items-center gap-2 text-sm">
            <StatusBadge
              tone={
                row.state === "SUCCESS" ? "success" : row.state === "FAILED" ? "danger" : "neutral"
              }
            >
              {stateText[row.state] ?? row.state}
            </StatusBadge>
            <span title={row.task_code}>{tasks.get(row.task_code)?.name ?? row.task_code}</span>
            <Badge>{row.mode === "provider" ? "真实模型" : "导入输出回放"}</Badge>
            <span className="text-xs text-secondary">{formatBeijingTime(row.created_at)}</span>
            {row.candidate_version_id === candidate && <Badge>当前候选</Badge>}
          </summary>
          {row.reason && <p className="mt-2 text-xs text-secondary">{row.reason}</p>}
          {row.result ? (
            <div className="mt-3 grid gap-2 @xl:grid-cols-2">
              <Side label="发布基线 A" side={row.result.baseline} />
              <Side label="候选版本 B" side={row.result.candidate} />
            </div>
          ) : (
            <p className="mt-2 text-xs text-secondary">测试任务：{row.id}</p>
          )}
        </details>
      ))}
      {!rows.length && <p className="text-sm text-secondary">暂无评测记录</p>}
      <Pagination {...pagination.controls} />
    </div>
  );
}

export function PromptReviewPanel({
  template,
  version,
  onChanged,
}: {
  template: PromptTemplate;
  version: PromptVersion;
  onChanged: () => void;
}) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const testRequest = useRef<{ fingerprint: string; key: string } | null>(null);
  const releaseRequest = useRef<{ fingerprint: string; key: string } | null>(null);
  const templates = useQuery({
    queryKey: ["prompts"],
    queryFn: ({ signal }) => listPrompts(signal),
  });
  const taskOptions = (templates.data ?? []).filter((item) => item.integration !== "shared");
  const [taskCode, setTaskCode] = useState(
    template.integration === "shared" ? "PT-025" : template.key,
  );
  const [mode, setMode] = useState<"replay" | "provider">(
    template.integration === "pilot" ? "provider" : "replay",
  );
  const [reviewModel, setReviewModel] = useState<"flash" | "pro">("flash");
  const [sourceRun, setSourceRun] = useState("");
  const [maxCost, setMaxCost] = useState("");
  const [sampleIds, setSampleIds] = useState("");
  const [envelope, setEnvelope] = useState<string | null>(null);
  const [label, setLabel] = useState("");
  const [baselineOutput, setBaselineOutput] = useState("");
  const [candidateOutput, setCandidateOutput] = useState("");
  const [confirmation, setConfirmation] = useState<"publish" | "rollback" | null>(null);
  const [reason, setReason] = useState("");
  const tests = useQuery({
    queryKey: testKey(template.id),
    queryFn: ({ signal }) => listPromptTests(template.id, signal),
    refetchInterval: (query) =>
      query.state.data?.items.some((row) => !terminal.has(row.state)) ? 2000 : false,
  });
  const samples = useQuery({
    queryKey: ["prompt-samples", template.id, taskCode],
    queryFn: ({ signal }) => listPromptSamples(template.id, taskCode, signal),
    enabled: true,
  });
  const tasks = new Map(taskOptions.map((item) => [item.key, item]));
  const current = tasks.get(taskCode);
  const taskPage = usePagination(taskOptions, "prompt.review.tasks.page", template.id, 10);
  const samplePage = usePagination(
    samples.data?.items ?? [],
    "prompt.review.samples.page",
    JSON.stringify([template.id, taskCode]),
    10,
  );
  const selectedSample = samples.data?.items.find((item) => item.id === sourceRun);
  const sampleOptions =
    selectedSample && !samplePage.items.some((item) => item.id === selectedSample.id)
      ? [selectedSample, ...samplePage.items]
      : samplePage.items;
  const taskPageOptions =
    current && !taskPage.items.some((item) => item.key === current.key)
      ? [current, ...taskPage.items]
      : taskPage.items;
  const canProvider = taskCode === "PT-025" || taskCode === "PT-026";
  const starter = JSON.stringify(
    {
      task_code: taskCode,
      mode: version.allowed_modes[0] ?? "pipeline",
      as_of: new Date().toISOString(),
      knowledge_cutoff: null,
      payload: Object.fromEntries(version.required_payload_keys.map((key) => [key, null])),
    },
    null,
    2,
  );
  const matching = (tests.data?.items ?? []).filter(
    (item) =>
      item.candidate_version_id === version.id &&
      item.baseline_version_id === template.published_version_id &&
      item.state === "SUCCESS" &&
      item.result?.safe_to_review &&
      (tasks.get(item.task_code)?.integration !== "pilot" || item.mode === "provider"),
  );
  const required =
    template.integration === "shared"
      ? taskOptions.filter((item) => item.integration !== "planned").map((item) => item.key)
      : [template.key];
  const outstanding = required.filter((key) => !matching.some((item) => item.task_code === key));
  const canPublish =
    version.state === "draft" && outstanding.length === 0 && !!template.published_version_id;
  const launch = useMutation({
    mutationFn: () => {
      if (!template.published_version_id) throw new Error("缺少发布基线");
      const data: ApiSchemas["PromptTest"] = {
        candidate_version_id: version.id,
        baseline_version_id: template.published_version_id,
        task_code: taskCode,
        mode,
      };
      if (mode === "provider") {
        if (!sourceRun || !Number.isFinite(Number(maxCost)) || Number(maxCost) <= 0)
          throw new Error("请选择历史运行并输入评测费用上限");
        data.source_run_id = sourceRun;
        data.review_model = reviewModel;
        data.max_cost_cny = maxCost;
      } else {
        data.sample_version_ids = sampleIds.split(/[\s,，]+/).filter(Boolean);
        data.envelope = objectJson(envelope ?? starter);
        data.baseline_output = objectJson(baselineOutput);
        data.candidate_output = objectJson(candidateOutput);
        data.model_label = label;
      }
      const fingerprint = JSON.stringify(data);
      if (testRequest.current?.fingerprint !== fingerprint)
        testRequest.current = { fingerprint, key: newIdempotencyKey() };
      return testPrompt(template.id, data, csrfToken, testRequest.current.key);
    },
    onSuccess: () => {
      testRequest.current = null;
      return client.invalidateQueries({ queryKey: testKey(template.id) });
    },
  });
  const release = useMutation({
    mutationFn: () => {
      if (!template.published_version_id || !reason.trim()) throw new Error("请填写确认说明");
      const base = { expected_published_version_id: template.published_version_id };
      const fingerprint = JSON.stringify({
        confirmation,
        base,
        reason,
        tests: matching.map((item) => item.id),
      });
      if (releaseRequest.current?.fingerprint !== fingerprint)
        releaseRequest.current = { fingerprint, key: newIdempotencyKey() };
      const key = releaseRequest.current.key;
      return confirmation === "publish"
        ? publishPrompt(
            version,
            { ...base, test_task_ids: matching.map((item) => item.id), review_note: reason },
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
  return (
    <div className="space-y-4 p-4 [&_span:has(>select)]:max-w-full [&_select]:min-w-0 [&_select]:truncate">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">历史样本 A/B 评测</h3>
        {version.state === "draft" && (
          <Button
            variant="primary"
            disabled={!canPublish || release.isPending}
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
      {version.state === "published" && (
        <p className="rounded-md bg-surface-muted px-3 py-2 text-sm text-secondary">
          V{version.revision} 是当前发布基线。请切换到草稿版本，或修改正文并保存草稿后再评测。
        </p>
      )}
      {version.state === "draft" && outstanding.length > 0 && (
        <p className="text-xs text-warning">
          发布需通过基线一致的样本评测及人工确认。待完成：
          {outstanding.map((code, index) => (
            <span key={code} title={code}>
              {index > 0 && "、"}
              {tasks.get(code)?.name ?? code}
            </span>
          ))}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {template.integration === "shared" && (
          <div className="min-w-0">
            <Select
              aria-label="评测场景"
              title={taskCode}
              value={taskCode}
              onChange={(e) => {
                setTaskCode(e.target.value);
                setSourceRun("");
                setEnvelope(null);
                if (!["PT-025", "PT-026"].includes(e.target.value)) setMode("replay");
              }}
            >
              {taskPageOptions.map((item) => (
                <option key={item.key} value={item.key} title={item.key}>
                  {item.name}
                </option>
              ))}
            </Select>
            <Pagination {...taskPage.controls} />
          </div>
        )}
        <Select
          aria-label="评测方式"
          value={mode}
          onChange={(e) => setMode(e.target.value === "provider" ? "provider" : "replay")}
        >
          <option value="replay">导入 A/B 输出，离线校验</option>
          {canProvider && <option value="provider">真实模型 A/B（授权场次）</option>}
        </Select>
      </div>
      {mode === "provider" ? (
        <div className="space-y-3 rounded-md border border-border bg-surface-muted/30 p-3">
          <p className="text-xs text-secondary">
            使用已登记历史运行精确重建输入，向当前获批模型调用基线和候选各一次。费用计入原场次及系统预算，超限或无法重建时停止。
          </p>
          <label className="block text-sm">
            本次 A/B 共用模型
            <Select
              aria-label="本次 A/B 共用模型"
              value={reviewModel}
              onChange={(e) => setReviewModel(e.target.value === "pro" ? "pro" : "flash")}
            >
              <option value="flash">DeepSeek Flash</option>
              <option value="pro">DeepSeek Pro（需另行授权）</option>
            </Select>
          </label>
          {samples.isError ? (
            <ReadFailure name="历史样本" retry={() => void samples.refetch()} />
          ) : (
            <div className="grid min-w-0 grid-cols-1 gap-1 text-sm">
              <label htmlFor="prompt-sample">历史运行</label>
              <Select
                className="w-full"
                id="prompt-sample"
                aria-label="历史运行"
                value={sourceRun}
                onChange={(e) => setSourceRun(e.target.value)}
              >
                <option value="">选择历史样本</option>
                {sampleOptions.map((item) => (
                  <option key={item.id} value={item.id}>
                    {formatBeijingTime(item.created_at)} · {item.provider} ·{" "}
                    {item.content_id.slice(0, 8)}
                  </option>
                ))}
              </Select>
              <Pagination {...samplePage.controls} />
              {samples.isSuccess && !samples.data.items.length && (
                <span className="text-xs text-secondary">暂无可选历史运行</span>
              )}
            </div>
          )}
          <label className="block space-y-1 text-sm">
            <span>本次费用上限（元）</span>
            <Input
              aria-label="本次费用上限"
              type="number"
              step="0.01"
              min="0.01"
              value={maxCost}
              onChange={(e) => setMaxCost(e.target.value)}
              placeholder="输入明确授权额度"
            />
          </label>
          <p className="text-xs text-warning">
            当前 Worker 必须拥有此历史场次对应的已有真实试用授权，系统不会自动扩大授权。
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          <p className="text-xs text-secondary">
            录入同一历史样本和模型配置下的 A/B
            输出，由系统执行结构及语义校验。回放不会发起真实调用，试用场景的正式发布仍需真实模型评测。
          </p>
          {samples.isSuccess && samples.data.items.length > 0 && (
            <div className="grid min-w-0 grid-cols-1 gap-1 text-sm">
              <label htmlFor="prompt-sample-reference">历史运行参考（填充已登记版本 ID）</label>
              <Select
                className="w-full"
                id="prompt-sample-reference"
                aria-label="历史运行参考"
                value={sourceRun}
                onChange={(event) => {
                  setSourceRun(event.target.value);
                  setSampleIds(
                    samples.data.items
                      .find((item) => item.id === event.target.value)
                      ?.input_version_ids.join(", ") ?? "",
                  );
                }}
              >
                <option value="">手动输入历史版本</option>
                {sampleOptions.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.content_title} · {formatBeijingTime(item.created_at)}
                  </option>
                ))}
              </Select>
              <Pagination {...samplePage.controls} />
            </div>
          )}
          <label className="block space-y-1 text-sm">
            <span>历史输入版本 ID（逗号分隔）</span>
            <Input
              aria-label="历史输入版本 ID"
              value={sampleIds}
              onChange={(e) => setSampleIds(e.target.value)}
              placeholder="已登记的 DocumentVersion UUID"
            />
          </label>
          <label className="block space-y-1 text-sm">
            <span>模型与参数说明</span>
            <Input
              aria-label="模型与参数说明"
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="填写两组输出使用的同一模型和参数"
            />
          </label>
          <label className="block space-y-1 text-sm">
            <span>历史输入 envelope</span>
            <textarea
              aria-label="历史输入 envelope"
              className={textarea}
              rows={8}
              value={envelope ?? starter}
              onChange={(e) => setEnvelope(e.target.value)}
            />
          </label>
          <div className="grid gap-2 @xl:grid-cols-2">
            <label className="space-y-1 text-sm">
              <span>A 基线输出 JSON</span>
              <textarea
                aria-label="A 基线输出 JSON"
                className={textarea}
                rows={6}
                value={baselineOutput}
                onChange={(e) => setBaselineOutput(e.target.value)}
              />
            </label>
            <label className="space-y-1 text-sm">
              <span>B 候选输出 JSON</span>
              <textarea
                aria-label="B 候选输出 JSON"
                className={textarea}
                rows={6}
                value={candidateOutput}
                onChange={(e) => setCandidateOutput(e.target.value)}
              />
            </label>
          </div>
        </div>
      )}
      {current?.integration === "pilot" && mode === "replay" && (
        <p className="text-xs text-warning">离线校验记录可辅助评审，不能用于试用场景的发布。</p>
      )}
      <Button
        variant="primary"
        disabled={
          version.state === "published" ||
          !template.published_version_id ||
          (mode === "provider"
            ? !sourceRun || !maxCost
            : !label || !baselineOutput || !candidateOutput)
        }
        loading={launch.isPending}
        onClick={() => launch.mutate()}
      >
        <FlaskConical />
        {mode === "provider" ? "授权并开始真实 A/B 测试" : "开始离线 A/B 校验"}
      </Button>
      {launch.isError && (
        <p role="alert" className="text-sm text-danger">
          {launch.error.message}
        </p>
      )}
      {release.isError && !confirmation && (
        <p role="alert" className="text-sm text-danger">
          {release.error.message}
        </p>
      )}
      <h3 className="flex items-center gap-2 text-sm font-semibold">
        <History className="size-4" />
        评测历史
      </h3>
      {tests.isPending ? (
        <InlineLoading label="读取评测记录" />
      ) : tests.isError ? (
        <ReadFailure name="评测记录" retry={() => void tests.refetch()} />
      ) : (
        <ReviewList rows={tests.data.items} candidate={version.id} tasks={tasks} />
      )}
      <Dialog
        open={confirmation !== null}
        onOpenChange={(open) => {
          if (!open && !release.isPending) setConfirmation(null);
        }}
      >
        <DialogContent variant="form">
          <DialogHeader>
            <DialogTitle>
              {confirmation === "publish" ? "确认发布提示词" : "确认回滚历史版本"}
            </DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              {confirmation === "publish"
                ? "确认已人工核对样本输出质量及安全约束。发布后新启动的 AI 任务使用新版本。"
                : "恢复历史已发布正文并创建新的版本，历史记录继续保留。"}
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

export function PromptRunsPanel({ template }: { template: PromptTemplate }) {
  const runs = useQuery({
    queryKey: ["prompt-runs", template.id],
    queryFn: ({ signal }) => listPromptRuns(template.id, signal),
  });
  const pagination = usePagination(runs.data?.items ?? [], "prompt.runs.page", template.id, 10);
  return (
    <div className="space-y-3 p-4">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-semibold">最近执行记录</h3>
        <Button size="compact" onClick={() => void runs.refetch()} loading={runs.isFetching}>
          刷新
        </Button>
      </div>
      {runs.isPending ? (
        <InlineLoading label="读取 AI 执行记录" />
      ) : runs.isError ? (
        <ReadFailure name="执行记录" retry={() => void runs.refetch()} />
      ) : runs.data.items.length ? (
        pagination.items.map((run) => (
          <details key={run.id} className="rounded-md border border-border p-3">
            <summary className="cursor-pointer flex flex-wrap items-center gap-2 text-sm">
              <Badge>V{run.revision}</Badge>
              <span>{run.task_code}</span>
              <StatusBadge tone={run.state === "VALIDATED" ? "success" : "neutral"}>
                {run.state}
              </StatusBadge>
              <span className="text-xs text-secondary">
                {run.provider} · {run.model}
              </span>
              <span className="text-xs text-secondary">
                {formatBeijingTime(run.created_at)} ·{" "}
                {run.cost_unknown ? "费用待对账" : `¥${run.cost_cny}`}
              </span>
            </summary>
            {run.compiled_prompt && (
              <pre className="mt-3 max-h-72 overflow-auto whitespace-pre-wrap break-words rounded bg-surface-muted p-3 text-xs leading-5">
                {run.compiled_prompt}
              </pre>
            )}
          </details>
        ))
      ) : (
        <p className="text-sm text-secondary">暂无实际运行记录</p>
      )}
      <Pagination {...pagination.controls} />
    </div>
  );
}
