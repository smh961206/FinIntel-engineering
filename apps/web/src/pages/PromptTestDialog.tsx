import { supportsProvider } from "./promptCatalog";
import {
  chapterPhaseNames,
  defaultEdition,
  legacyEditions,
  manualEditions,
} from "./summaryProfiles";
import { Tabs, TabsContent } from "../components/ui/tabs";
import { SummaryProfileTabs } from "./SummaryProfileTabs";
import { chapterReplay } from "./summaryStages";
import { Textarea } from "../components/ui/textarea";
import { SegmentedControl } from "../components/ui/segmented-control";
import { Pagination } from "../components/Pagination";
import { usePagination } from "../lib/usePagination";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useId, useMemo, useRef, useState } from "react";
import { FlaskConical, Info, Wallet } from "lucide-react";
import {
  listPromptSamples,
  testPrompt,
  type PromptTemplate,
  type PromptVersion,
} from "../api/prompts";
import type { ApiSchemas } from "../api/client";
import { ReadFailure } from "../components/ReadFailure";
import { Badge } from "../components/ui/badge";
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

const replayPhases = [...manualEditions, ...legacyEditions];

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function objectJson(text: string) {
  if (!text) return null;
  try {
    const value: unknown = JSON.parse(text);
    return isObject(value) ? value : null;
  } catch {
    return null;
  }
}

function inspectReplay(text: string, taskCode: string) {
  const sample = objectJson(text);
  const payload =
    sample?.task_code === taskCode && isObject(sample.payload) ? sample.payload : null;
  const edition = payload?.edition;
  const chapter = chapterReplay(payload);
  const phase =
    chapter || (typeof edition === "string" && replayPhases.includes(edition) ? edition : "");
  let error = "";
  if (sample && sample.task_code !== taskCode) error = `历史输入的 task_code 应为 ${taskCode}。`;
  else if (!sample || !payload) error = "请补全历史输入 JSON 和 payload 对象。";
  else if (taskCode === "PT-010" && !phase)
    error = `请选择与历史输入对应的回放阶段（payload.edition）。${chapterPhaseNames}不使用此字段。`;
  else if (!sample.mode || !sample.as_of || !Object.hasOwn(sample, "knowledge_cutoff"))
    error = "请补全历史输入的 mode、as_of 和 knowledge_cutoff 字段。";
  return { sample, payload, phase, chapter, error };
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
    supportsProvider(template) ? "provider" : "replay",
  );
  const [reviewModel, setReviewModel] = useState<"flash" | "pro">("flash");
  const [sourceRun, setSourceRun] = useState("");
  const [maxCost, setMaxCost] = useState("");
  const [sampleIds, setSampleIds] = useState("");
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
  const canProvider = supportsProvider(current);
  const provider = mode === "provider" && canProvider;
  const taskPage = usePagination(taskOptions, "prompt.review.tasks.page", template.id, 10);
  const samplePage = usePagination(
    samples.data?.items ?? [],
    "prompt.review.samples.page",
    JSON.stringify([template.id, taskCode]),
    10,
  );
  const selectedSample = samples.data?.items.find(
    (item) => item.id === (provider ? sourceRun : reference),
  );
  const sampleOptions =
    selectedSample && !samplePage.items.some((item) => item.id === selectedSample.id)
      ? [selectedSample, ...samplePage.items]
      : samplePage.items;
  const taskPageOptions =
    current && !taskPage.items.some((item) => item.key === current.key)
      ? [current, ...taskPage.items]
      : taskPage.items;
  const [asOf, setAsOf] = useState(() => new Date().toISOString());
  const input =
    envelope ??
    JSON.stringify(
      {
        task_code: taskCode,
        mode: version.allowed_modes[0] ?? "pipeline",
        as_of: asOf,
        knowledge_cutoff: null,
        payload: {
          ...Object.fromEntries(version.required_payload_keys.map((key) => [key, null])),
          ...(taskCode === "PT-010" ? { edition: defaultEdition, timeline: [] } : {}),
        },
      },
      null,
      2,
    );
  const inputErrorId = useId();
  const costHintId = useId();
  const referenceHintId = useId();
  const { sample, payload, phase, chapter, error } = useMemo(
    () => inspectReplay(input, taskCode),
    [input, taskCode],
  );
  const baselineJson = useMemo(() => objectJson(baselineOutput), [baselineOutput]);
  const candidateJson = useMemo(() => objectJson(candidateOutput), [candidateOutput]);
  const launch = useMutation({
    mutationFn: () => {
      if (!template.published_version_id) throw new Error("缺少发布基线");
      const data: ApiSchemas["PromptTest"] = {
        candidate_version_id: version.id,
        baseline_version_id: template.published_version_id,
        task_code: taskCode,
        mode: provider ? "provider" : "replay",
      };
      if (provider) {
        if (!selectedSample || !Number.isFinite(Number(maxCost)) || Number(maxCost) <= 0)
          throw new Error("请选择历史运行并输入评测费用上限");
        data.source_run_id = sourceRun;
        data.review_model = reviewModel;
        data.max_cost_cny = maxCost;
      } else {
        if (error || !sample || !baselineJson || !candidateJson)
          throw new Error(error || "基线和候选输出都须为 JSON 对象。");
        data.sample_version_ids = sampleIds.split(/[\s,，]+/).filter(Boolean);
        data.envelope = sample;
        data.baseline_output = baselineJson;
        data.candidate_output = candidateJson;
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
  function changeEdition(edition: string) {
    if (!sample || !payload || chapter || edition === phase) return;
    if (!manualEditions.includes(edition)) return;
    if (launch.isError) launch.reset();
    setEnvelope(JSON.stringify({ ...sample, payload: { ...payload, edition } }, null, 2));
  }

  const validCost = Number.isFinite(Number(maxCost)) && Number(maxCost) > 0;
  const ready = provider
    ? samples.isSuccess && !!selectedSample && validCost
    : !error && !!(label.trim() && baselineJson && candidateJson);
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (launch.isPending) return;
        launch.reset();
        setMaxCost("");
        if (next && envelope === null) setAsOf(new Date().toISOString());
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
      <DialogContent variant="regular" className="w-[720px]">
        <DialogHeader>
          <DialogTitle icon={FlaskConical}>新建 A/B 评测</DialogTitle>
          <DialogDescription className="mt-2 flex flex-wrap items-center gap-2">
            <span className="wrap-anywhere">{template.name}</span>
            <span className="flex flex-wrap items-center gap-1.5">
              <Badge>A 基线 {baseline}</Badge>
              <Badge className="border-accent/20 bg-accent-soft text-accent">
                B 候选 V{version.revision}
              </Badge>
            </span>
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="@container px-4 sm:px-5 [&_label]:font-medium [&_input]:font-normal [&_textarea]:font-normal [&_select]:truncate [&_select]:font-normal [&_nav]:border-0 [&_nav]:p-0">
          <fieldset
            disabled={launch.isPending}
            className="min-w-0 space-y-4 text-sm"
            onChange={() => {
              if (launch.isError) launch.reset();
            }}
          >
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
                    setAsOf(new Date().toISOString());
                    setBaselineOutput("");
                    setCandidateOutput("");
                    const next = taskOptions.find((item) => item.key === e.target.value);
                    if (!supportsProvider(next)) setMode("replay");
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
                className="grid w-full grid-cols-2 [&_button]:min-h-8 @sm:[&_button]:text-sm"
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
                <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
                  <label htmlFor="prompt-sample">{provider ? "历史运行" : "历史运行参考"}</label>
                  <Pagination {...samplePage.controls} />
                </div>
                <Select
                  id="prompt-sample"
                  aria-describedby={provider ? undefined : referenceHintId}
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
                {!provider && (
                  <p id={referenceHintId} className="text-xs text-secondary">
                    选择参考运行只会填入版本 ID，仍需粘贴历史输入和两组输出。
                  </p>
                )}
              </div>
            ) : (
              provider && (
                <p className="text-secondary">暂无可选历史运行，请先完成一次已授权的场次运行。</p>
              )
            )}
            {provider ? (
              <>
                <div className="grid grid-cols-1 items-start gap-3 @md:grid-cols-2">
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
                      aria-describedby={costHintId}
                      aria-invalid={!!maxCost && !validCost}
                      type="number"
                      step="any"
                      min="0"
                      value={maxCost}
                      onChange={(e) => setMaxCost(e.target.value)}
                      placeholder="两次调用合计，需大于 0"
                    />
                  </label>
                </div>
                <div
                  id={costHintId}
                  className="flex items-start gap-2 rounded-lg bg-warning/10 px-3 py-2.5 text-xs leading-5 text-warning"
                >
                  <Wallet aria-hidden className="mt-0.5 size-4 shrink-0" />
                  <div>
                    {maxCost && !validCost && (
                      <p role="alert" className="font-medium text-danger">
                        请输入大于 0 的费用上限。
                      </p>
                    )}
                    <p className="font-medium">基线和候选各调用一次，共用本次费用上限。</p>
                    <p className="text-secondary">
                      仅限已授权的已结束场次。费用超限或无法准确还原样本时停止。
                    </p>
                  </div>
                </div>
              </>
            ) : (
              <div className="space-y-3">
                <div className="grid grid-cols-1 gap-3 @xl:grid-cols-2">
                  <label className="grid grid-cols-1 gap-1.5">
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
                  <label className="grid grid-cols-1 gap-1.5">
                    <span>模型与参数说明</span>
                    <Input
                      aria-label="模型与参数说明"
                      value={label}
                      onChange={(e) => setLabel(e.target.value)}
                      placeholder="填写两组输出共用的模型和参数"
                    />
                  </label>
                </div>
                <div className="flex items-start gap-2 rounded-lg bg-surface-muted px-3 py-2 text-xs leading-5 text-secondary">
                  <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-accent" />
                  <p>
                    使用同一样本和模型配置的两组输出，仅在本地校验。
                    {current?.integration === "pilot" && (
                      <span className="font-medium text-warning">
                        {canProvider
                          ? "发布仍需真实模型评测。"
                          : "此场景暂不支持在此发起真实模型评测，离线结果仅供审阅。"}
                      </span>
                    )}
                  </p>
                </div>
                {taskCode === "PT-010" && (
                  <Tabs className="min-w-0 space-y-1.5" value={phase} onValueChange={changeEdition}>
                    <p className="font-medium">回放阶段</p>
                    <SummaryProfileTabs
                      replayPhase={phase}
                      disabled={!payload || !!chapter}
                      errorId={error ? inputErrorId : undefined}
                    />
                    {phase && (
                      <TabsContent
                        value={phase}
                        tabIndex={-1}
                        className="px-1 text-xs leading-5 text-secondary"
                      >
                        {chapter
                          ? `已根据原文引用识别为「${chapter}」。如需切换，请粘贴其他阶段的历史输入。`
                          : `${chapterPhaseNames}由系统根据粘贴的历史输入自动识别。`}
                      </TabsContent>
                    )}
                  </Tabs>
                )}
                <label className="grid grid-cols-1 gap-1.5">
                  <span>
                    历史输入{" "}
                    <span className="text-xs font-normal text-secondary">envelope · JSON</span>
                  </span>
                  <Textarea
                    aria-label="历史输入 envelope"
                    aria-invalid={!!error}
                    aria-describedby={error ? inputErrorId : undefined}
                    spellCheck={false}
                    className="bg-surface-muted/40 font-mono text-xs leading-5 aria-invalid:border-danger"
                    rows={5}
                    value={input}
                    onChange={(e) => setEnvelope(e.target.value)}
                  />
                </label>
                {error && (
                  <p id={inputErrorId} role="alert" className="text-xs text-danger">
                    {error}
                  </p>
                )}
                <div className="grid min-w-0 grid-cols-1 gap-3 @xl:grid-cols-2">
                  <label className="grid min-w-0 grid-cols-1 content-start gap-1.5">
                    <span>A 基线输出 JSON</span>
                    <Textarea
                      aria-label="A 基线输出 JSON"
                      aria-invalid={!!baselineOutput && !baselineJson}
                      spellCheck={false}
                      className="bg-surface-muted/40 font-mono text-xs leading-5 aria-invalid:border-danger"
                      rows={4}
                      value={baselineOutput}
                      onChange={(e) => setBaselineOutput(e.target.value)}
                    />
                    {baselineOutput && !baselineJson && (
                      <span role="alert" className="text-xs text-danger">
                        请填写有效的基线输出 JSON 对象。
                      </span>
                    )}
                  </label>
                  <label className="grid min-w-0 grid-cols-1 content-start gap-1.5">
                    <span>B 候选输出 JSON</span>
                    <Textarea
                      aria-label="B 候选输出 JSON"
                      aria-invalid={!!candidateOutput && !candidateJson}
                      spellCheck={false}
                      className="bg-surface-muted/40 font-mono text-xs leading-5 aria-invalid:border-danger"
                      rows={4}
                      value={candidateOutput}
                      onChange={(e) => setCandidateOutput(e.target.value)}
                    />
                    {candidateOutput && !candidateJson && (
                      <span role="alert" className="text-xs text-danger">
                        请填写有效的候选输出 JSON 对象。
                      </span>
                    )}
                  </label>
                </div>
              </div>
            )}
          </fieldset>
        </DialogBody>
        <DialogFooter className="px-4 sm:px-5">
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
