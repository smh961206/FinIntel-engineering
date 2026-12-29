import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, GitFork, ListOrdered, Layers, ReceiptText } from "lucide-react";
import { type ReactNode, useState } from "react";
import { Link, useParams } from "react-router-dom";
import type { ApiSchemas } from "../api/client";
import { readPromptVersion } from "../api/prompts";
import { queryKeys } from "../api/queryKeys";
import { getTaskTrace, tracePageSize, type TraceSection } from "../api/tasks";
import { CopyValue, ManualCopy } from "../components/CopyValue";
import { SearchInput } from "../components/ui/search-input";
import { Pagination } from "../components/Pagination";
import { PanelHeading } from "../components/PanelHeader";
import { ReadFailure } from "../components/ReadFailure";
import { Button } from "../components/ui/button";
import { taskDisplayState } from "./taskGuidance";
import { TaskStatusBadge, taskStateLabels } from "../components/taskStatus";
import { RowSkeletons } from "../components/Loading";
import { useCursorPagination } from "../lib/usePagination";
import { cn, formatBeijingTime, type DisplayPrecision } from "../lib/utils";
import { summaryProfiles } from "./summaryProfiles";
import { useCallLookup } from "./useCallLookup";
import { reservationOrigin } from "./billingNavigation";
import { billAmount, taskBill, taskUsage } from "./taskBill";
import { formatUsage } from "../lib/usage";
import {
  taskStatusInfo,
  taskCenterLabels,
  taskTitle,
  terminalTaskStates,
} from "./taskPresentation";

const sections = {
  timeline: { title: "执行步骤", icon: ListOrdered, empty: "暂无可用的执行步骤记录。" },
  calls: { title: "外部服务调用明细", icon: ReceiptText, empty: "暂无真实外部服务调用记录。" },
  relations: { title: "关联任务", icon: GitFork, empty: "暂无关联任务。" },
  versions: { title: "提示词与模型版本", icon: Layers, empty: "暂无已登记的执行版本。" },
};
const directions = {
  upstream: "上游",
  downstream: "下游",
  related: "同场生成",
  original: "原任务",
  rerun: "重跑任务",
};
const businessRoles = {
  source_transcript: "来源转写",
  correction: "对应校对",
  source_corrections: "来源校对",
  reading_layout: "使用此校对的语义分段",
  timeline: "使用此校对的时间轴",
  entity_recognition: "实体识别",
  source_report: "来源阶段报告",
  report_index: "报告索引",
} as const;
const states = { submitted: "待结算", unknown: "待对账", settled: "已结算" };
const services = new Map([
  ["chat", "对话"],
  ["asr", "语音转写"],
  ["ocr", "文字识别"],
]);
const supplierRoles = { initial: "首次识别", empty_recovery: "空文本恢复" };
const promptKinds = {
  instruction: "提示词指令",
  decision_protocol: "决策协议",
  repair: "修复要求",
  input: "样本输入",
  tool_result: "工具结果",
  previous_output: "上次模型输出",
} as const;
const preprocessingLabels = new Map([
  ["pcm16-v1", "原始音频"],
  ["gain-v1", "自动增益"],
]);
const profileLabels = new Map<string, string>(summaryProfiles.map(([key, label]) => [key, label]));

function InfoPill({
  children,
  tone = "neutral",
  title,
}: {
  children: ReactNode;
  tone?: "neutral" | "accent" | "warning";
  title?: string;
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex max-w-full items-center rounded-md border px-1.5 py-0.5 text-[11px] leading-4 tabular-nums",
        tone === "neutral" && "border-border/70 bg-surface-muted/60 text-secondary",
        tone === "accent" && "border-accent/20 bg-accent/5 text-accent",
        tone === "warning" && "border-warning/30 bg-warning/10 text-warning",
      )}
    >
      <span className="min-w-0 break-words">{children}</span>
    </span>
  );
}

type CallLookup = Pick<ReturnType<typeof useCallLookup>, "highlight" | "target" | "matchedRequest">;
type RequestTarget = { id: string; attemptNo: number; target: CallLookup["target"] } | undefined;

function SupplierAttemptRow({
  attempt,
  matchedAttempt,
  target,
}: {
  attempt: ApiSchemas["TaskSupplierAttempt"];
  matchedAttempt: number | undefined;
  target: CallLookup["target"] | undefined;
}) {
  const matched = matchedAttempt !== undefined;
  const [showId, setShowId] = useState(matched);
  const role = supplierRoles[attempt.role];
  return (
    <li
      className={cn("space-y-0.5 border-l-2 pl-2.5", matched ? "border-accent" : "border-border")}
    >
      {matched && (
        <p
          ref={target}
          tabIndex={-1}
          className="rounded-control bg-accent-soft px-2 py-1 font-medium text-accent focus-visible:outline-accent"
        >
          匹配请求 · 第 {matchedAttempt} 次尝试 · {role}
        </p>
      )}
      <p className="flex flex-wrap items-baseline justify-between gap-x-2 text-secondary">
        <span>
          {role} · {preprocessingLabels.get(attempt.preprocessing) ?? attempt.preprocessing} ·
          {attempt.outcome === "text" ? " 返回文本" : " 空文本"}
        </span>
        <span className="font-medium tabular-nums text-ink">
          用量 {formatUsage(attempt.input_tokens + attempt.output_tokens, attempt.audio_seconds)} ·
          按供应商用量估算 <span>{billAmount(attempt.amount, attempt.currency, false)}</span>
        </span>
      </p>
      <p className="flex flex-wrap items-center gap-x-2 text-muted">
        <Button
          type="button"
          variant="ghost"
          size="compact"
          className="h-6 px-1 text-[11px] text-muted pointer-coarse:h-11"
          aria-expanded={showId}
          aria-label={`${showId ? "收起" : "查看"}${role}的供应商请求标识`}
          onClick={() => setShowId((open) => !open)}
        >
          请求标识
          <ChevronDown aria-hidden className={showId ? "size-3 rotate-180" : "size-3"} />
        </Button>
      </p>
      {showId && (
        <div className="flex items-center gap-1">
          <p className="min-w-0 break-all font-mono text-muted">
            供应商请求 #{attempt.provider_request_id}
          </p>
          <CopyValue
            label={role + "的供应商请求号"}
            value={attempt.provider_request_id}
            compact
            className="pointer-coarse:size-11"
          />
        </div>
      )}
    </li>
  );
}

function SupplierAttempts({
  attempts,
  match,
}: {
  attempts: ApiSchemas["TaskSupplierAttempt"][];
  match: RequestTarget;
}) {
  if (!attempts.length) return null;
  return (
    <div className="space-y-1 rounded-control bg-surface-muted/50 px-2.5 py-2">
      <p className="text-muted">合并结算含 {attempts.length} 次供应商请求</p>
      <ol className="space-y-1.5">
        {attempts.map((attempt, index) => (
          <SupplierAttemptRow
            key={attempt.role + String(index)}
            attempt={attempt}
            matchedAttempt={match?.id === attempt.provider_request_id ? match.attemptNo : undefined}
            target={match?.target}
          />
        ))}
      </ol>
    </div>
  );
}

function PromptSnapshot({ snapshot }: { snapshot: ApiSchemas["TaskPromptSnapshot"] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="space-y-1.5">
      <Button
        type="button"
        variant="secondary"
        size="compact"
        className="h-auto min-h-8 w-full justify-between border-border px-3 py-1 text-accent hover:bg-surface-muted pointer-coarse:min-h-11"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <span>{open ? "收起" : "查看"}编译后的提示词</span>
        <span className="ml-auto shrink-0 text-muted">{snapshot.messages.length} 段消息</span>
        <ChevronDown
          aria-hidden
          className={
            open ? "size-4 rotate-180 transition-transform" : "size-4 transition-transform"
          }
        />
      </Button>
      {open && (
        <div className="space-y-2 rounded-control border border-border bg-surface-muted/35 p-2.5">
          <p className="text-muted">
            以下为本次实际发送的完整消息，并保留供应商请求中的实际角色。工具结果按运行时宿主协议以
            user 角色发送，分类依据固定标记识别。
          </p>
          {snapshot.messages.map((message, index) => (
            <section key={String(index)} className="space-y-1">
              <p className="font-medium text-ink">
                {promptKinds[message.kind]} · {index + 1}
                <span className="ml-2 font-normal text-muted">实际角色 {message.role}</span>
              </p>
              <pre className="app-scrollbar max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-control bg-surface p-2 font-sans">
                {message.content}
              </pre>
            </section>
          ))}
          <p className="break-all font-mono text-[11px] text-muted">
            消息摘要 {snapshot.messages_hash}
          </p>
        </div>
      )}
    </div>
  );
}

function callTotals(call: ApiSchemas["TaskCall"], precision: DisplayPrecision = "compact") {
  const tokens =
    call.input_tokens == null && call.output_tokens == null
      ? null
      : (call.input_tokens ?? 0) + (call.output_tokens ?? 0);
  const amount =
    call.amount === null
      ? states[call.state]
      : billAmount(call.amount, call.currency, call.estimated, call.cost_sources, precision);
  return { amount, usage: formatUsage(tokens, call.audio_seconds, precision) };
}

function CallRow({ call, match }: { call: ApiSchemas["TaskCall"]; match: RequestTarget }) {
  const { taskId } = useParams();
  const [showIds, setShowIds] = useState(false);
  const [manual, setManual] = useState<string | null>(null);
  const supplierAttempts = call.supplier_attempts ?? [];
  const { amount, usage: totalUsage } = callTotals(call);
  const usage = [
    call.input_tokens != null && "输入 " + String(call.input_tokens) + " Token",
    call.output_tokens != null && "输出 " + String(call.output_tokens) + " Token",
    call.pages != null && String(call.pages) + " 页",
  ]
    .filter(Boolean)
    .join(" · ");
  const model =
    [
      call.model_id,
      call.model_version && call.model_version !== call.model_id ? call.model_version : null,
    ]
      .filter(Boolean)
      .join(" · ") || "模型未记录";
  return (
    <div className="space-y-2 py-2">
      <div className="flex items-center justify-between gap-2">
        <span className="flex min-w-0 items-center gap-1.5 font-medium text-ink">
          <span className="size-1.5 shrink-0 rounded-full bg-accent/70" aria-hidden />
          <span className="min-w-0 wrap-anywhere">
            {providerLabel(call.provider)} ·{" "}
            {call.tool || services.get(call.service) || call.service}
          </span>
        </span>
        <span
          className={cn(
            "shrink-0",
            call.state === "unknown" ? "font-medium text-warning" : "text-muted",
          )}
        >
          {states[call.state]}
        </span>
      </div>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 tabular-nums">
        <span className="max-w-full wrap-anywhere">
          用量 <span className="font-medium text-ink">{totalUsage}</span>
        </span>
        {call.amount !== null && (
          <span className="max-w-full wrap-anywhere">
            费用{" "}
            <span title={callTotals(call, "exact").amount} className="font-medium text-ink">
              {amount}
            </span>
          </span>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-1.5 text-secondary">
        <span className="min-w-0 max-w-full truncate font-mono text-[11px]" title={model}>
          {model}
        </span>
        <time
          dateTime={call.created_at}
          title={formatBeijingTime(call.created_at, "exact")}
          className="text-[11px] text-muted"
        >
          {formatBeijingTime(call.created_at)}
        </time>
        <Link
          className="text-xs text-accent hover:underline"
          to={`/settings/billing?reservation=${call.id}`}
          state={reservationOrigin(taskId, call.id)}
        >
          查看该笔预留
        </Link>
        {usage && <span className="basis-full text-muted">{usage}</span>}
        {call.request_profile && (
          <InfoPill tone="accent">
            {profileLabels.get(call.request_profile) ?? call.request_profile}
          </InfoPill>
        )}
        {call.thinking != null && (
          <InfoPill>{call.thinking ? "深度思考开启" : "深度思考关闭"}</InfoPill>
        )}
        {call.cache_hit_input_tokens != null && (
          <InfoPill title={`缓存命中 ${call.cache_hit_input_tokens} Token`}>
            缓存命中 {call.cache_hit_input_tokens} Token
          </InfoPill>
        )}
        {call.cache_miss_input_tokens != null && (
          <InfoPill title={`未命中 ${call.cache_miss_input_tokens} Token`}>
            未命中 {call.cache_miss_input_tokens} Token
          </InfoPill>
        )}
      </div>
      {call.service === "chat" &&
        (call.prompt_snapshot ? (
          <PromptSnapshot snapshot={call.prompt_snapshot} />
        ) : (
          <p className="text-muted">该调用未保存编译后的提示词。</p>
        ))}
      <SupplierAttempts attempts={supplierAttempts} match={match} />
      <Button
        type="button"
        variant="ghost"
        size="compact"
        className="h-6 px-1 text-[11px] text-muted pointer-coarse:h-11"
        aria-expanded={showIds}
        aria-label={`${showIds ? "收起" : "查看"}调用 #${call.id.slice(0, 8)} 技术标识`}
        onClick={() => setShowIds((open) => !open)}
      >
        技术标识
        <ChevronDown
          aria-hidden
          className={
            showIds ? "size-3 rotate-180 transition-transform" : "size-3 transition-transform"
          }
        />
      </Button>
      {showIds && (
        <div className="space-y-1">
          <p className="break-all font-mono text-muted">
            调用 #{call.id.slice(0, 8)} · 运行 #{call.run_id.slice(0, 8)}
          </p>
          <div className="flex flex-wrap gap-2">
            <CopyValue
              label="预留编号"
              value={call.id}
              showLabel
              onBlocked={setManual}
              className="pointer-coarse:min-h-11"
            />
            <CopyValue
              label="运行编号"
              value={call.run_id}
              showLabel
              onBlocked={setManual}
              className="pointer-coarse:min-h-11"
            />
          </div>
          <ManualCopy text={manual} close={() => setManual(null)} />
        </div>
      )}
    </div>
  );
}

function PromptBody({ prompt }: { prompt: ApiSchemas["TaskPrompt"] }) {
  const query = useQuery({
    queryKey: ["prompt-version", prompt.id],
    queryFn: ({ signal }) => readPromptVersion(prompt.id, signal),
  });
  if (query.isPending) return <RowSkeletons rows={1} label="读取历史模板" />;
  if (query.isError)
    return (
      <ReadFailure name="历史模板" retry={() => void query.refetch()} retrying={query.isFetching} />
    );
  const version = query.data;
  if (
    version.id !== prompt.id ||
    version.template_id !== prompt.template_id ||
    version.revision !== prompt.revision
  )
    return <p>版本与任务记录不一致，无法展示。</p>;
  return (
    <pre className="app-scrollbar max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-control bg-surface-muted p-2 font-sans">
      {version.body}
    </pre>
  );
}

function FrozenPrompt({ prompt }: { prompt: ApiSchemas["TaskPrompt"] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="space-y-2 pt-1">
      <Button
        type="button"
        variant="secondary"
        size="compact"
        className="h-auto min-h-8 w-full justify-between border-border px-3 py-1 text-accent hover:bg-surface-muted pointer-coarse:min-h-11"
        aria-expanded={open}
        aria-label={`${open ? "收起" : "查看"}冻结模板 ${prompt.code} · V${prompt.revision}`}
        onClick={() => setOpen((value) => !value)}
      >
        {open ? "收起" : "查看"}冻结模板 {prompt.code} · V{prompt.revision}
        <ChevronDown
          aria-hidden
          className={open ? "rotate-180 transition-transform" : "transition-transform"}
        />
      </Button>
      {open && <PromptBody prompt={prompt} />}
    </div>
  );
}

function RunDetails({ run }: { run: ApiSchemas["TaskRun"] }) {
  return (
    <>
      {run.policy_revision != null && (
        <div className="flex flex-wrap items-center gap-1.5 py-0.5">
          <InfoPill>策略 #{run.policy_revision}</InfoPill>
          <InfoPill tone="accent">
            {profileLabels.get(run.request_profile ?? "") ?? run.scene}
          </InfoPill>
          <InfoPill>深度思考{run.thinking ? "开启" : "关闭"}</InfoPill>
        </div>
      )}
      <p className="truncate text-secondary" title={run.model_versions.join("、") || "未记录"}>
        模型回执版本 {run.model_versions.join("、") || "未记录"}
      </p>
      <p className="text-secondary">
        配置版本 {run.config_version ?? "未记录"} · 运行配置{" "}
        {run.runtime_revision === null ? "未记录" : "V" + String(run.runtime_revision)}
      </p>
      <p className="text-muted" title={run.id}>
        运行 #{run.id.slice(0, 8)} · {formatBeijingTime(run.created_at)}
      </p>
      {run.prompts.length ? (
        run.prompts.map((prompt, index) => (
          <FrozenPrompt key={prompt.id + String(index)} prompt={prompt} />
        ))
      ) : (
        <p>无可见的提示词版本</p>
      )}
    </>
  );
}

function RunRow({ run }: { run: ApiSchemas["TaskRun"] }) {
  const [open, setOpen] = useState(false);
  const label = `${run.scene} · 第 ${run.attempt_no} 次尝试`;
  return (
    <>
      <button
        type="button"
        className="flex w-full items-center justify-between gap-3 rounded-control px-2 py-1 text-left transition-colors hover:bg-surface-muted focus-visible:outline-accent"
        aria-expanded={open}
        aria-label={`${open ? "收起" : "展开"}${label}的模型、版本与冻结模板`}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="min-w-0">
          <span className="block truncate font-medium text-ink">
            {label}
            {run.simulated && " · 离线回放"}
          </span>
          <span className="block truncate text-muted">
            {run.provider ?? "供应商未记录"} · {run.model_id ?? "模型未记录"}
          </span>
        </span>
        <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-muted">
          {open ? "收起" : "版本与模板"}
          <ChevronDown
            aria-hidden
            className={
              open ? "size-3.5 rotate-180 transition-transform" : "size-3.5 transition-transform"
            }
          />
        </span>
      </button>
      {open && (
        <div className="space-y-1 px-2 pt-1">
          <RunDetails run={run} />
        </div>
      )}
    </>
  );
}

function RequestFinder({ find, busy }: { find: (value: string) => void; busy: boolean }) {
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  function change(next: string) {
    setValue(next);
    find("");
  }
  return (
    <div className="mb-2">
      <Button
        size="compact"
        variant="ghost"
        className="pointer-coarse:h-11"
        aria-expanded={open}
        onClick={() => {
          if (open) change("");
          setOpen(!open);
        }}
      >
        按请求号查找
        <ChevronDown aria-hidden className={open ? "rotate-180" : undefined} />
      </Button>
      {open && (
        <form
          autoComplete="off"
          className="space-y-1.5 p-1"
          onSubmit={(event) => {
            event.preventDefault();
            if (value.trim() && !busy) find(value.trim());
          }}
        >
          <div className="flex items-center gap-2">
            <SearchInput
              label="供应商请求号"
              placeholder="完整供应商请求号"
              clearLabel="清空请求号"
              value={value}
              onChange={change}
              autoFocus
            />
            <Button type="submit" className="pointer-coarse:h-11" disabled={!value.trim() || busy}>
              查找
            </Button>
          </div>
          <p className="text-muted">仅查本任务已留存请求号的合并结算记录。最多自动读取 10 页。</p>
        </form>
      )}
    </div>
  );
}

function CallSummary({
  total,
  bill,
  usage,
}: {
  total: number;
  bill?: string | undefined;
  usage?: string | undefined;
}) {
  return (
    <div className="mb-2 flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <span className="font-medium text-ink">共 {total} 条调用记录</span>
      {bill && (
        <span>
          费用 <span className="font-medium tabular-nums text-ink">{bill}</span>
        </span>
      )}
      {usage && <span className="tabular-nums">用量 {usage}</span>}
    </div>
  );
}

function CallGroup({
  lookup,
  label,
  items,
  dense,
}: {
  lookup: CallLookup;
  label: string;
  items: ApiSchemas["TaskCall"][];
  dense: boolean;
}) {
  const attention = items.filter((call) => call.state !== "settled");
  const settled = items.filter((call) => call.state === "settled");
  const collapsible = dense && settled.length > 0;
  const [open, setOpen] = useState(
    !collapsible || items.some((item) => item.id === lookup.highlight),
  );
  const visible = collapsible && !open ? attention : items;
  const labelText = (
    <span className="min-w-0 flex-1">
      {label} · {items.length} 条记录
      {attention.length > 0 && (
        <span className="ml-2 inline-block whitespace-nowrap font-normal text-warning">
          含待核对费用
        </span>
      )}
    </span>
  );
  return (
    <section className="min-w-0">
      {collapsible ? (
        <button
          type="button"
          className="flex w-full items-center justify-between gap-2 rounded-control px-3 py-1.5 text-left text-[11px] font-medium text-secondary transition-colors hover:bg-surface-muted hover:text-ink focus-visible:outline-accent"
          aria-expanded={open}
          aria-label={
            open
              ? `收起${label} ${items.length} 条记录明细`
              : attention.length > 0
                ? `展开其余 ${settled.length} 条${label}记录明细`
                : `展开${label} ${items.length} 条记录明细`
          }
          onClick={() => setOpen((value) => !value)}
        >
          {labelText}
          <span className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap font-normal text-muted">
            {open
              ? "收起"
              : attention.length > 0
                ? `展开其余 ${settled.length} 条`
                : `展开 ${items.length} 条`}
            <ChevronDown
              aria-hidden
              className={
                open ? "size-3.5 rotate-180 transition-transform" : "size-3.5 transition-transform"
              }
            />
          </span>
        </button>
      ) : dense ? (
        <div className="flex min-w-0 items-center gap-2 rounded-control px-3 py-1.5 text-[11px] font-medium text-secondary">
          {labelText}
        </div>
      ) : null}
      {visible.length > 0 && (
        <ul className="divide-y divide-border">
          {visible.map((call) => (
            <li key={call.id} className="min-w-0">
              {call.id === lookup.highlight && !lookup.matchedRequest && (
                <p
                  ref={lookup.target}
                  tabIndex={-1}
                  className="mb-1 scroll-mt-3 rounded-control bg-accent-soft px-3 py-1 font-medium text-accent focus-visible:outline-accent"
                >
                  账单对应调用 · 第 {call.attempt_no} 次尝试 · 预留 #{call.id.slice(0, 8)}
                </p>
              )}
              <CallRow
                call={call}
                match={
                  call.id === lookup.highlight && lookup.matchedRequest
                    ? {
                        id: lookup.matchedRequest,
                        attemptNo: call.attempt_no,
                        target: lookup.target,
                      }
                    : undefined
                }
              />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function AttemptCalls({
  lookup,
  calls,
  total,
  paged,
}: {
  lookup: CallLookup;
  calls: ApiSchemas["TaskCall"][];
  total: number;
  paged: boolean;
}) {
  const groups = new Map<number, ApiSchemas["TaskCall"][]>();
  for (const call of calls) {
    const rows = groups.get(call.attempt_no) ?? [];
    rows.push(call);
    groups.set(call.attempt_no, rows);
  }
  return Array.from(groups, ([number, rows]) => {
    const supplierCount = rows.reduce(
      (total, call) => total + Math.max(call.supplier_attempts?.length ?? 0, 1),
      0,
    );
    const kinds = new Map<string, ApiSchemas["TaskCall"][]>();
    for (const call of rows) {
      const category =
        call.category ??
        (["asr", "audio_transcription", "speech"].includes(call.service)
          ? "audio_transcription"
          : ["chat", "completion", "completions", "responses", "model"].includes(call.service)
            ? "model"
            : "other");
      const provider = call.provider.trim().toLowerCase();
      const key =
        category === "audio_transcription" ? "audio_transcription" : category + ":" + provider;
      const items = kinds.get(key) ?? [];
      items.push(call);
      kinds.set(key, items);
    }
    return (
      <section key={number} className="min-w-0">
        {(total > 1 || number > 1 || supplierCount > 1) && (
          <h4 className="rounded-md bg-surface-muted/70 px-3 py-1.5 font-medium text-ink">
            第 {number} 次尝试 · {paged ? "本页 " : ""}
            {supplierCount} 次供应商调用
          </h4>
        )}
        {Array.from(kinds, ([key, items]) => {
          const label =
            key === "audio_transcription"
              ? "音频转写"
              : key.startsWith("model:")
                ? `${providerLabel(items[0]?.provider ?? "")} 调用`
                : "其他服务调用";
          return (
            <CallGroup
              lookup={lookup}
              key={items.some((item) => item.id === lookup.highlight) ? key + ":matched" : key}
              label={label}
              items={items}
              dense={total > 3 || total > calls.length}
            />
          );
        })}
      </section>
    );
  });
}

function providerLabel(provider: string) {
  const normalized = provider.trim().toLowerCase();
  if (normalized === "deepseek") return "DeepSeek";
  return provider.trim() || "模型服务";
}

const relationGroups = [
  { key: "upstream", title: "上游来源", relations: ["upstream"] },
  { key: "downstream", title: "下游影响", relations: ["downstream"] },
  { key: "related", title: "同场生成任务", relations: ["related"] },
  { key: "rerun", title: "重跑关系", relations: ["original", "rerun"] },
] as const;

function RelationGroups({ items }: { items: ApiSchemas["TaskRelation"][] }) {
  // 依赖与同场记录可能指向同一任务。只合并本页展示，保留每种关系和服务端分页。
  const targets = new Map<string, { item: ApiSchemas["TaskRelation"]; labels: string[] }>();
  for (const item of items) {
    const label = item.business_role
      ? businessRoles[item.business_role]
      : directions[item.relation];
    const row = targets.get(item.id);
    if (row) {
      if (row.item.relation === "related") row.item = item;
      row.labels.push(label);
    } else {
      targets.set(item.id, { item, labels: [label] });
    }
  }
  const rows = Array.from(targets.values());
  return (
    <div className="space-y-3">
      {relationGroups.map((group) => {
        const groupRows = rows.filter(({ item }) =>
          group.relations.some((relation) => relation === item.relation),
        );
        if (!groupRows.length) return null;
        return (
          <section key={group.key} aria-label={group.title}>
            <h4 className="pb-1 text-[11px] font-medium text-secondary">{group.title}</h4>
            <ul className="divide-y divide-border">
              {groupRows.map(({ item, labels }) => (
                <li key={item.id} className="min-w-0">
                  <Link
                    className="flex items-center gap-2 py-2 hover:text-accent"
                    to={"/tasks/" + item.id}
                  >
                    <span className="min-w-0 flex-1">
                      <span className="font-medium text-ink">
                        {taskTitle(item.kind, item.stage)}
                      </span>{" "}
                      <span title={item.id} className="text-muted">
                        #{item.id.slice(0, 8)}
                      </span>
                      <span
                        className={
                          labels.length > 1 || item.business_role || group.key === "rerun"
                            ? "block text-secondary"
                            : "sr-only"
                        }
                      >
                        {labels.join(" · ")}
                      </span>
                    </span>
                    <TaskStatusBadge state={item.state} />
                    <ChevronRight className="size-4 shrink-0" aria-hidden />
                  </Link>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}

function RunList({ runs }: { runs: ApiSchemas["TaskRun"][] }) {
  return (
    <ul className="divide-y divide-border">
      {runs.map((run) => (
        <li key={run.id + String(run.attempt_no)} className="min-w-0 space-y-1 py-3 first:pt-0">
          <RunRow run={run} />
        </li>
      ))}
    </ul>
  );
}

function ExecutionTimeline({
  points,
  task,
}: {
  points: ApiSchemas["TaskTimelinePoint"][];
  task?: ApiSchemas["Task"] | undefined;
}) {
  return (
    <ol aria-label="任务阶段" className="pb-2 pt-1">
      {points.map(({ point_id, state, recorded_at, duration_ms, attempt_no }) => {
        const terminal = terminalTaskStates.includes(state);
        const display =
          task &&
          (state === "PARTIAL_SUCCESS" || state === "SUCCESS") &&
          (task.state === "PARTIAL_SUCCESS" || task.state === "SUCCESS")
            ? taskDisplayState(task)
            : null;
        const label =
          state === "RUNNING"
            ? attempt_no
              ? `第 ${attempt_no} 次执行`
              : "执行"
            : state === "QUEUED"
              ? "入队"
              : display
                ? taskCenterLabels[display]
                : taskStateLabels[state];
        return (
          <li
            key={point_id}
            className="relative ml-1 flex flex-wrap items-baseline gap-x-3 border-l border-border pb-2 pl-4 last:border-transparent last:pb-0"
          >
            <span
              aria-hidden
              className={cn(
                "absolute -left-1 top-1.5 size-2 rounded-full bg-muted",
                state === "RUNNING" && "bg-accent",
                (display ?? state) === "SUCCESS" && "bg-success",
                state === "FAILED" && "bg-danger",
              )}
            />
            <div className="flex grow flex-wrap items-baseline gap-x-2">
              <span className="font-medium text-ink">{label}</span>
              {!terminal && (
                <span>
                  {duration_ms == null
                    ? "耗时未知"
                    : duration_ms < 1000
                      ? `耗时 ${duration_ms} 毫秒`
                      : `耗时 ${duration_ms / 1000} 秒`}
                </span>
              )}
            </div>
            {recorded_at ? (
              <time className="text-muted" dateTime={recorded_at}>
                {formatBeijingTime(recorded_at, "exact")}
              </time>
            ) : (
              "时间未知"
            )}
          </li>
        );
      })}
    </ol>
  );
}

const auxiliarySteps = {
  "live_segment.classify_entities": {
    steps: ["来源校对", "核对实体", "发布关联"],
    note: "无外部调用。",
  },
  "live.partial_report": {
    steps: ["检查覆盖范围", "生成并校验报告", "发布"],
    note: "当前模型调用为离线回放。",
  },
  "live.partial_report.index": {
    steps: ["读取冻结报告", "建立本地分块", "保存"],
    note: "无外部调用。",
  },
} as const;

function AuxiliarySteps({ taskKind }: { taskKind: keyof typeof auxiliarySteps }) {
  const guide = auxiliarySteps[taskKind];
  return (
    <div className="space-y-2 py-1">
      <ol aria-label="辅助任务步骤" className="flex flex-wrap items-center gap-1.5">
        {guide.steps.map((step, index) => (
          <li key={step} className="flex items-center gap-1.5">
            <span className="rounded-full bg-surface-muted px-2 py-0.5 text-ink">
              {index + 1}. {step}
            </span>
            {index < guide.steps.length - 1 && (
              <ChevronRight aria-hidden className="size-3 text-muted" />
            )}
          </li>
        ))}
      </ol>
      <p className="text-muted">{guide.note}</p>
    </div>
  );
}

type TraceProps = {
  id: string;
  bill?: string | undefined;
  usage?: string | undefined;
  taskKind?: string | undefined;
} & (
  | { section: "timeline"; phase: string; task?: ApiSchemas["Task"] }
  | { section: "calls"; task: ApiSchemas["Task"]; requestedCall?: string | null | undefined }
  | { section: Exclude<TraceSection, "timeline" | "calls" | "slice"> }
);

function emptyCalls(task: ApiSchemas["Task"]) {
  switch (task.kind) {
    case "live.partial_report":
      return "当前模型调用为离线回放，未发生真实外部服务调用。";
    case "live_segment.classify_entities":
    case "live.partial_report.index":
      return "无外部调用。";
    case "live_segment.correct": {
      const { reconcile, controlled } = taskStatusInfo(task);
      if (reconcile) return "校对调用结果待核对，暂无可展示的调用明细。";
      const source = task.context?.correction_source;
      if (source === "legacy") return "历史任务采用本地直通，保留原稿，未调用校对模型。";
      if (source === "simulated" || (source == null && task.context?.simulated))
        return "本次为离线模拟校对，没有真实模型调用记录。";
      if (source === "model") return "已确认由模型校对，暂无对应的调用明细。";
      if (task.state === "SUCCESS") return "暂无校对调用记录，无法确认是否调用过模型。";
      if (controlled) return `${controlled}暂无校对调用记录。`;
      return `校对任务${taskStateLabels[task.state]}，暂无模型调用记录。`;
    }
    default:
      return sections.calls.empty;
  }
}

export function TaskTraceContent(props: TraceProps) {
  if (props.section === "timeline" && props.taskKind && props.taskKind in auxiliarySteps) {
    return <AuxiliarySteps taskKind={props.taskKind as keyof typeof auxiliarySteps} />;
  }
  return <TaskTraceQuery key={props.id + props.section} {...props} />;
}

function TaskTraceQuery(props: TraceProps) {
  const { id, section } = props;
  const { title } = sections[section];
  const empty = props.section === "calls" ? emptyCalls(props.task) : sections[section].empty;
  const requestedCall = props.section === "calls" ? props.requestedCall : null;
  const query = useInfiniteQuery({
    ...(requestedCall && { refetchOnMount: "always" as const }),
    // 单纯进度事件不会改变阶段，避免随每次进度刷新扫描事件表。
    queryKey:
      props.section === "timeline"
        ? ["task-timeline", id, props.phase]
        : [...queryKeys.task(id), "trace", section],
    ...(section === "timeline" && { retry: false, staleTime: 0 }),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => getTaskTrace(id, section, pageParam, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const pagination = useCursorPagination("task.trace." + section, id, query, tracePageSize);
  const {
    records,
    status,
    message,
    highlight,
    target,
    matchedRequest,
    findRequest,
    resumeAfterError,
  } = useCallLookup(requestedCall, query, pagination.page, pagination.goToLoadedPage);
  const current = records?.pages[pagination.page];
  const first = current?.items[0];
  const single =
    section === "calls" &&
    current?.total_count === 1 &&
    first &&
    "run_id" in first &&
    first.state === "settled" &&
    !first.supplier_attempts?.length
      ? callTotals(first, "exact")
      : null;
  return (
    <>
      {message && (
        <p
          ref={status}
          role="status"
          tabIndex={-1}
          className="mb-2 scroll-mt-3 text-xs text-secondary"
        >
          {message}
        </p>
      )}
      {query.isPending && <RowSkeletons rows={2} label={"读取" + title} />}
      {query.isError && (!current || !query.isFetchNextPageError) && (
        <div className="pb-2">
          <ReadFailure
            name={title}
            stale={!!current}
            retrying={query.isFetching}
            retry={() => {
              void query.refetch();
              resumeAfterError?.();
            }}
          />
        </div>
      )}
      {current && (
        <div className="min-w-0 break-words text-xs leading-5 tabular-nums text-secondary">
          {section === "timeline" ? (
            current.total_count > 0 ? (
              <>
                <ExecutionTimeline
                  task={props.task}
                  points={current.items.filter((item) => "point_id" in item)}
                />
                <Pagination flush {...pagination.controls} />
              </>
            ) : (
              <p>{empty}</p>
            )
          ) : (
            <>
              {section === "calls" ? (
                current.total_count > 0 ? (
                  <>
                    {(!single ||
                      (props.bill && taskBill(props.task, "exact") !== single.amount) ||
                      (props.usage && taskUsage(props.task, "exact") !== single.usage)) && (
                      <CallSummary
                        total={current.total_count}
                        bill={props.bill}
                        usage={props.usage}
                      />
                    )}
                    {props.task.kind === "live_segment.correct" && (
                      <p className="mb-2 px-1 text-muted">
                        真实模型校对会在同一次请求中携带冻结的财经词库，词库核对不单独产生外部调用。
                      </p>
                    )}
                    {(current.total_count > tracePageSize ||
                      current.items.some(
                        (item) => "run_id" in item && item.supplier_attempts?.length,
                      )) && <RequestFinder find={findRequest} busy={query.isFetching} />}
                    <AttemptCalls
                      lookup={{ highlight, target, matchedRequest }}
                      key={pagination.page}
                      calls={current.items.filter((item) => "run_id" in item)}
                      total={current.total_count}
                      paged={current.total_count > tracePageSize}
                    />
                  </>
                ) : (
                  <p>{empty}</p>
                )
              ) : current.total_count > 0 ? (
                section === "relations" ? (
                  <RelationGroups items={current.items.filter((item) => "relation" in item)} />
                ) : (
                  <RunList runs={current.items.filter((item) => "prompts" in item)} />
                )
              ) : (
                <p className={section === "relations" ? "-my-1 text-muted" : undefined}>{empty}</p>
              )}
            </>
          )}
        </div>
      )}
      {current && section !== "timeline" && (
        <Pagination
          flush
          {...pagination.controls}
          next={() => {
            const pending = pagination.controls.next();
            if (pagination.controls.failed) resumeAfterError?.();
            return pending;
          }}
        />
      )}
    </>
  );
}

export function TaskTrace(props: TraceProps) {
  const { section } = props;
  const [open, setOpen] = useState(false);
  const { icon, title } = sections[section];
  return (
    <details
      className="group/trace min-w-0"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-4 py-3 text-left transition-colors interactive-row hover:bg-surface-muted/70 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent group-open/trace:bg-accent-soft/35 [&::-webkit-details-marker]:hidden">
        <PanelHeading as="span" icon={icon}>
          {title}
        </PanelHeading>
        <ChevronDown
          aria-hidden
          className="size-4 shrink-0 text-muted transition-transform group-open/trace:rotate-180"
        />
      </summary>
      {open && <TaskTraceContent {...props} />}
    </details>
  );
}
