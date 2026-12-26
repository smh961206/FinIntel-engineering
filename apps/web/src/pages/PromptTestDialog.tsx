import { chapterReplay } from "./summaryStages";
import { Textarea } from "../components/ui/textarea";
import { SegmentedControl } from "../components/ui/segmented-control";
import { Pagination } from "../components/Pagination";
import { usePagination } from "../lib/usePagination";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { FlaskConical } from "lucide-react";
import {
  listPromptSamples,
  testPrompt,
  type PromptTemplate,
  type PromptVersion,
} from "../api/prompts";
import type { ApiSchemas } from "../api/client";
import { ReadFailure } from "../components/ReadFailure";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogTrigger,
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

const realTasks = new Set(["PT-025", "PT-026", "PT-003", "PT-004", "PT-010", "PT-027"]);

function objectJson(text: string): Record<string, unknown> {
  const parsed: unknown = JSON.parse(text);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
    throw new Error("请输入 JSON 对象");
  return parsed as Record<string, unknown>;
}

function replayPayload(text: string) {
  try {
    const { payload } = objectJson(text);
    if (payload && typeof payload === "object" && !Array.isArray(payload))
      return payload as Record<string, unknown>;
  } catch {
    // 输入未完成时保留用户正在编辑的内容。
  }
  return null;
}

export function PromptTestDialog({
  template,
  version,
  taskOptions,
  baseline,
  primary,
  disabled = false,
  disabledReason,
  onCreated,
}: {
  template: PromptTemplate;
  version: PromptVersion;
  taskOptions: PromptTemplate[];
  baseline: string;
  primary: boolean;
  disabled?: boolean;
  disabledReason?: string | undefined;
  onCreated: (id: string) => Promise<void>;
}) {
  const { csrfToken } = useSession();
  const [open, setOpen] = useState(false);
  const testRequest = useRef<{ fingerprint: string; key: string } | null>(null);
  const [reference, setReference] = useState("");
  const [taskCode, setTaskCode] = useState(
    template.integration === "shared" ? "PT-025" : template.key,
  );
  const [mode, setMode] = useState<"replay" | "provider">(
    realTasks.has(taskCode) && template.integration === "pilot" ? "provider" : "replay",
  );
  const [reviewModel, setReviewModel] = useState<"flash" | "pro">("flash");
  const [sourceRun, setSourceRun] = useState("");
  const [maxCost, setMaxCost] = useState("");
  const [sampleIds, setSampleIds] = useState("");
  const [asOf] = useState(() => new Date().toISOString());
  const [envelope, setEnvelope] = useState<string | null>(null);
  const [label, setLabel] = useState("");
  const [baselineOutput, setBaselineOutput] = useState("");
  const [candidateOutput, setCandidateOutput] = useState("");
  const samples = useQuery({
    queryKey: ["prompt-samples", template.id, taskCode],
    queryFn: ({ signal }) => listPromptSamples(template.id, taskCode, signal),
    enabled: open,
  });
  const current = taskOptions.find((item) => item.key === taskCode);
  const taskPage = usePagination(taskOptions, "prompt.review.tasks.page", template.id, 10);
  const samplePage = usePagination(
    samples.data?.items ?? [],
    "prompt.review.samples.page",
    JSON.stringify([template.id, taskCode]),
    10,
  );
  const selectedSample = samples.data?.items.find(
    (item) => item.id === (mode === "provider" ? sourceRun : reference),
  );
  const sampleOptions =
    selectedSample && !samplePage.items.some((item) => item.id === selectedSample.id)
      ? [selectedSample, ...samplePage.items]
      : samplePage.items;
  const taskPageOptions =
    current && !taskPage.items.some((item) => item.key === current.key)
      ? [current, ...taskPage.items]
      : taskPage.items;
  const canProvider = realTasks.has(taskCode);
  const starter = JSON.stringify(
    {
      task_code: taskCode,
      mode: version.allowed_modes[0] ?? "pipeline",
      as_of: asOf,
      knowledge_cutoff: null,
      payload: {
        ...Object.fromEntries(version.required_payload_keys.map((key) => [key, null])),
        ...(taskCode === "PT-010" ? { edition: "综述", timeline: [] } : {}),
      },
    },
    null,
    2,
  );
  const phases = ["概览", "详述", "综述", "补充"];
  const payload = taskCode === "PT-010" ? replayPayload(envelope ?? starter) : null;
  const chapter = chapterReplay(payload);
  const phase =
    chapter ||
    (typeof payload?.edition === "string" && phases.includes(payload.edition)
      ? payload.edition
      : "");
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
        if (!selectedSample || !Number.isFinite(Number(maxCost)) || Number(maxCost) <= 0)
          throw new Error("请选择历史运行并输入评测费用上限");
        data.source_run_id = sourceRun;
        data.review_model = reviewModel;
        data.max_cost_cny = maxCost;
      } else {
        data.sample_version_ids = sampleIds.split(/[\s,，]+/).filter(Boolean);
        const sample = objectJson(envelope ?? starter);
        if (taskCode === "PT-010" && !phase) throw new Error("请核对历史输入中的回放阶段");
        data.envelope = sample;
        data.baseline_output = objectJson(baselineOutput);
        data.candidate_output = objectJson(candidateOutput);
        data.model_label = label;
      }
      const fingerprint = JSON.stringify(data);
      if (testRequest.current?.fingerprint !== fingerprint)
        testRequest.current = { fingerprint, key: newIdempotencyKey() };
      return testPrompt(template.id, data, csrfToken, testRequest.current.key);
    },
    onSuccess: async (result) => {
      testRequest.current = null;
      setMaxCost("");
      await onCreated(result.task_id);
      setOpen(false);
    },
  });
  const provider = mode === "provider";
  const ready = provider
    ? samples.isSuccess &&
      !!selectedSample &&
      Number.isFinite(Number(maxCost)) &&
      Number(maxCost) > 0
    : (taskCode !== "PT-010" || !!phase) &&
      !!(label.trim() && baselineOutput.trim() && candidateOutput.trim());
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (launch.isPending) return;
        launch.reset();
        setMaxCost("");
        setOpen(next);
      }}
    >
      <DialogTrigger asChild>
        <Button
          variant={primary ? "primary" : "secondary"}
          disabled={disabled}
          title={disabled ? disabledReason : undefined}
        >
          <FlaskConical />
          新建评测
        </Button>
      </DialogTrigger>
      <DialogContent variant="regular">
        <DialogHeader>
          <DialogTitle icon={FlaskConical}>新建 A/B 评测</DialogTitle>
          <DialogDescription>
            {template.name} · 基线 {baseline} 与候选 V{version.revision}
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="@container [&_span:has(>select)]:max-w-full [&_select]:min-w-0 [&_select]:truncate [&_nav]:border-0 [&_nav]:p-0">
          <fieldset disabled={launch.isPending} className="min-w-0 space-y-4 text-sm">
            {template.integration === "shared" && (
              <div className="grid grid-cols-1 gap-1">
                <label htmlFor="prompt-review-task">评测场景</label>
                <Select
                  id="prompt-review-task"
                  className="w-full"
                  value={taskCode}
                  onChange={(e) => {
                    setTaskCode(e.target.value);
                    setSourceRun("");
                    setReference("");
                    setMaxCost("");
                    setSampleIds("");
                    setEnvelope(null);
                    setBaselineOutput("");
                    setCandidateOutput("");
                    launch.reset();
                    if (!realTasks.has(e.target.value)) setMode("replay");
                  }}
                >
                  {taskPageOptions.map((item) => (
                    <option key={item.key} value={item.key}>
                      {item.name}
                    </option>
                  ))}
                </Select>
                <Pagination {...taskPage.controls} />
              </div>
            )}
            {canProvider && (
              <SegmentedControl
                label="评测方式"
                className="grid w-full grid-cols-2"
                options={[
                  ["provider", "真实模型 · 付费"],
                  ["replay", "离线回放 · 免费"],
                ]}
                value={mode}
                onChange={(value) => {
                  if (mode !== value) {
                    launch.reset();
                    setMaxCost("");
                    setMode(value);
                  }
                }}
              />
            )}
            {samples.isError ? (
              <ReadFailure name="历史样本" retry={() => void samples.refetch()} />
            ) : samples.isPending ? (
              <InlineLoading label="读取历史样本" />
            ) : samples.data.items.length ? (
              <div className="grid grid-cols-1 gap-1.5">
                <label htmlFor="prompt-sample">{provider ? "历史运行" : "历史运行参考"}</label>
                <Select
                  id="prompt-sample"
                  className="w-full"
                  value={provider ? sourceRun : reference}
                  onChange={(event) => {
                    const id = event.target.value;
                    if (provider) {
                      setSourceRun(id);
                      setMaxCost("");
                    } else {
                      setReference(id);
                      setSampleIds(
                        samples.data.items
                          .find((item) => item.id === id)
                          ?.input_version_ids.join(", ") ?? "",
                      );
                    }
                  }}
                >
                  <option value="">{provider ? "选择历史样本" : "手动输入历史版本"}</option>
                  {sampleOptions.map((item) => (
                    <option key={item.id} value={item.id}>
                      {formatBeijingTime(item.created_at)} ·{" "}
                      {item.content_title || item.content_id.slice(0, 8)} · {item.provider}
                    </option>
                  ))}
                </Select>
                <Pagination {...samplePage.controls} />
              </div>
            ) : (
              provider && (
                <p className="text-secondary">暂无可选历史运行，请先完成一次已授权的场次运行。</p>
              )
            )}
            {provider ? (
              <>
                <div className="grid grid-cols-1 gap-3 @md:grid-cols-2">
                  <label className="grid grid-cols-1 gap-1.5">
                    本次 A/B 共用模型
                    <Select
                      className="w-full"
                      aria-label="本次 A/B 共用模型"
                      value={reviewModel}
                      onChange={(e) => {
                        setReviewModel(e.target.value === "pro" ? "pro" : "flash");
                        setMaxCost("");
                      }}
                    >
                      <option value="flash">DeepSeek Flash</option>
                      <option value="pro">DeepSeek Pro（需另行授权）</option>
                    </Select>
                  </label>
                  <label className="grid grid-cols-1 gap-1.5">
                    本次费用上限（元）
                    <Input
                      aria-label="本次费用上限"
                      type="number"
                      step="any"
                      min="0"
                      value={maxCost}
                      onChange={(e) => setMaxCost(e.target.value)}
                      placeholder="输入两次调用的总上限"
                    />
                  </label>
                </div>
                <p className="rounded-md bg-surface-muted px-3 py-2 text-xs leading-5 text-secondary">
                  仅限已授权的结束场次。基线和候选各调用一次，按本次上限计费。超限或无法精确还原样本时停止。
                </p>
              </>
            ) : (
              <div className="space-y-3">
                <p className="text-xs leading-5 text-secondary">
                  导入同一样本、同一模型配置的两组输出，仅在本地校验。
                  {current?.integration === "pilot" && (
                    <span className="text-warning">
                      {canProvider
                        ? "发布仍需真实模型评测。"
                        : "此场景暂不支持在此发起真实模型评测，离线结果仅供审阅。"}
                    </span>
                  )}
                </p>
                <label className="block space-y-1 text-sm">
                  <span>历史输入版本 ID（逗号分隔）</span>
                  <Input
                    aria-label="历史输入版本 ID"
                    value={sampleIds}
                    onChange={(e) => {
                      setReference("");
                      setSampleIds(e.target.value);
                    }}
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
                {taskCode === "PT-010" && (
                  <label className="block space-y-1 text-sm">
                    <span>回放阶段</span>
                    <Select
                      className="w-full"
                      aria-label="回放阶段"
                      value={phase}
                      disabled={!payload || !!chapter}
                      onChange={(e) => {
                        if (!payload || chapter) return;
                        setEnvelope(
                          JSON.stringify(
                            {
                              ...objectJson(envelope ?? starter),
                              payload: { ...payload, edition: e.target.value },
                            },
                            null,
                            2,
                          ),
                        );
                        launch.reset();
                      }}
                    >
                      {chapter && <option value={chapter}>{chapter}</option>}
                      {!phase && (
                        <option value="" disabled>
                          请核对历史输入
                        </option>
                      )}
                      {phases.map((name) => (
                        <option key={name} value={name}>
                          {name}
                        </option>
                      ))}
                    </Select>
                    <span className="block text-xs text-secondary">
                      粘贴不含 edition 的分章输入后，系统根据原文引用自动识别分页或归并。
                    </span>
                  </label>
                )}
                <label className="block space-y-1 text-sm">
                  <span>历史输入 envelope</span>
                  <Textarea
                    aria-label="历史输入 envelope"
                    className="font-mono text-xs leading-5"
                    rows={5}
                    value={envelope ?? starter}
                    onChange={(e) => setEnvelope(e.target.value)}
                  />
                </label>
                <div className="grid gap-2 @xl:grid-cols-2">
                  <label className="space-y-1 text-sm">
                    <span>A 基线输出 JSON</span>
                    <Textarea
                      aria-label="A 基线输出 JSON"
                      className="font-mono text-xs leading-5"
                      rows={4}
                      value={baselineOutput}
                      onChange={(e) => setBaselineOutput(e.target.value)}
                    />
                  </label>
                  <label className="space-y-1 text-sm">
                    <span>B 候选输出 JSON</span>
                    <Textarea
                      aria-label="B 候选输出 JSON"
                      className="font-mono text-xs leading-5"
                      rows={4}
                      value={candidateOutput}
                      onChange={(e) => setCandidateOutput(e.target.value)}
                    />
                  </label>
                </div>
              </div>
            )}
          </fieldset>
        </DialogBody>
        <DialogFooter>
          {launch.isError && (
            <p role="alert" className="w-full text-sm text-danger break-words">
              {launch.error.message}
            </p>
          )}
          <DialogClose asChild>
            <Button disabled={launch.isPending}>取消</Button>
          </DialogClose>
          <Button
            variant="primary"
            disabled={!ready}
            loading={launch.isPending}
            onClick={() => launch.mutate()}
          >
            {provider ? "授权并开始真实 A/B 测试" : "开始离线 A/B 校验"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
