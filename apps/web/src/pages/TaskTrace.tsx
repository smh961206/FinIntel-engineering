import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, GitFork, ListOrdered, Layers, ReceiptText } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import type { ApiSchemas } from "../api/client";
import { readPromptVersion } from "../api/prompts";
import { queryKeys } from "../api/queryKeys";
import { getTaskTrace, tracePageSize, type TraceSection } from "../api/tasks";
import { Pagination } from "../components/Pagination";
import { PanelHeading } from "../components/PanelHeader";
import { ReadFailure } from "../components/ReadFailure";
import { TaskStatusBadge, taskStateLabels } from "../components/taskStatus";
import { RowSkeletons } from "../components/Loading";
import { useCursorPagination } from "../lib/usePagination";
import { cn, formatBeijingTime } from "../lib/utils";
import { billAmount } from "./taskBill";
import { taskTitle, terminalTaskStates } from "./taskPresentation";

const sections = {
  timeline: { title: "执行时间线", icon: ListOrdered, empty: "暂无可用的执行时间记录。" },
  calls: { title: "外部服务调用明细", icon: ReceiptText, empty: "暂无真实外部服务调用记录。" },
  relations: { title: "关联任务", icon: GitFork, empty: "暂无可见的直接依赖或重跑任务。" },
  versions: { title: "提示词与模型版本", icon: Layers, empty: "暂无已登记的执行版本。" },
};
const directions = { upstream: "上游", downstream: "下游", original: "原任务", rerun: "重跑任务" };
const states = { submitted: "待结算", unknown: "待对账", settled: "已入账" };
const services = new Map([
  ["chat", "对话"],
  ["asr", "语音转写"],
  ["ocr", "文字识别"],
]);

function CallRow({ call }: { call: ApiSchemas["TaskCall"] }) {
  const usage = [
    call.input_tokens != null && "输入 " + String(call.input_tokens) + " Token",
    call.output_tokens != null && "输出 " + String(call.output_tokens) + " Token",
    call.audio_seconds != null && call.audio_seconds + " 秒音频",
    call.pages != null && String(call.pages) + " 页",
  ]
    .filter(Boolean)
    .join(" · ");
  const model = [call.model_id ?? "模型未记录", call.model_version].filter(Boolean).join(" · ");
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <span className="font-medium text-ink">
          {call.provider} · {call.tool || services.get(call.service) || call.service}
        </span>
        <span
          className={cn(
            "font-medium tabular-nums",
            call.state === "unknown" ? "text-warning" : "text-ink",
          )}
        >
          {call.amount === null
            ? states[call.state]
            : billAmount(call.amount, call.currency, call.estimated)}
        </span>
      </div>
      <p className="truncate" title={model}>
        {model}
      </p>
      <p className="flex flex-wrap gap-x-2 text-secondary">
        <span>{usage || "用量未记录"}</span>
        <span>{formatBeijingTime(call.created_at)}</span>
      </p>
      <p className="font-mono text-muted" title={call.id}>
        调用 #{call.id.slice(0, 8)} · 运行 #{call.run_id.slice(0, 8)}
        {call.amount !== null && " · " + states[call.state]}
      </p>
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
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer py-1 font-medium text-accent">
        {prompt.code} · V{prompt.revision}
      </summary>
      {open && <PromptBody prompt={prompt} />}
    </details>
  );
}

function RunRow({ run }: { run: ApiSchemas["TaskRun"] }) {
  return (
    <>
      <p className="font-medium text-ink">
        {run.scene} · 第 {run.attempt_no} 次尝试{run.simulated && " · 模拟"}
      </p>
      <p
        className="truncate"
        title={`${run.provider ?? "供应商未记录"} · ${run.model_id ?? "模型未记录"}`}
      >
        {run.provider ?? "供应商未记录"} · {run.model_id ?? "模型未记录"}
      </p>
      <p className="truncate" title={run.model_versions.join("、") || "未记录"}>
        模型回执版本 {run.model_versions.join("、") || "未记录"}
      </p>
      <p>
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

function AttemptCalls({ calls, paged }: { calls: ApiSchemas["TaskCall"][]; paged: boolean }) {
  const groups = new Map<number, ApiSchemas["TaskCall"][]>();
  for (const call of calls) {
    const rows = groups.get(call.attempt_no) ?? [];
    rows.push(call);
    groups.set(call.attempt_no, rows);
  }
  return Array.from(groups, ([number, rows]) => (
    <details key={number} open className="group/attempt border-t border-border">
      <summary className="flex cursor-pointer list-none items-center justify-between bg-surface-muted px-4 py-2 font-medium">
        第 {number} 次尝试 · {paged ? "本页 " : ""}
        {rows.length} 次调用
        <ChevronDown aria-hidden className="size-3.5 group-open/attempt:rotate-180" />
      </summary>
      <ul className="divide-y divide-border">
        {rows.map((call) => (
          <li key={call.id} className="min-w-0 space-y-1 px-4 py-3">
            <CallRow call={call} />
          </li>
        ))}
      </ul>
    </details>
  ));
}

function ExecutionTimeline({ points }: { points: ApiSchemas["TaskTimelinePoint"][] }) {
  return (
    <ol aria-label="任务阶段" className="px-4 pb-3">
      {points.map(({ point_id, state, recorded_at, duration_ms, attempt_no }) => {
        const terminal = terminalTaskStates.includes(state);
        const label =
          state === "RUNNING"
            ? attempt_no
              ? `第 ${attempt_no} 次执行`
              : "执行"
            : state === "QUEUED"
              ? "入队"
              : taskStateLabels[state];
        return (
          <li
            key={point_id}
            className="relative ml-1 border-l border-border pb-3 pl-4 last:border-transparent last:pb-0"
          >
            <span
              aria-hidden
              className={cn(
                "absolute -left-1 top-1.5 size-2 rounded-full bg-muted",
                state === "RUNNING" && "bg-accent",
                state === "SUCCESS" && "bg-success",
                (state === "FAILED" || state === "PARTIAL_SUCCESS") && "bg-danger",
              )}
            />
            <div className="flex flex-wrap items-baseline justify-between gap-x-2">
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
              <time dateTime={recorded_at}>{formatBeijingTime(recorded_at)}</time>
            ) : (
              "时间未知"
            )}
          </li>
        );
      })}
    </ol>
  );
}

type TraceProps = { id: string } & (
  { section: "timeline"; phase: string } | { section: Exclude<TraceSection, "timeline"> }
);

export function TaskTraceContent(props: TraceProps) {
  const { id, section } = props;
  const { title, empty } = sections[section];
  const query = useInfiniteQuery({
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
  const current = query.data?.pages[pagination.page];
  if (query.isPending) return <RowSkeletons rows={2} label={"读取" + title} />;
  return (
    <>
      {query.isError && !query.isFetchNextPageError && (
        <div className="px-4 pb-3">
          <ReadFailure
            name={title}
            stale={!!current}
            retrying={query.isFetching}
            retry={() => void query.refetch()}
          />
        </div>
      )}
      {current && (
        <div className="min-w-0 break-words text-xs leading-5 tabular-nums text-secondary">
          <p className="px-4 pb-2">
            {current.total_count
              ? "共 " + String(current.total_count) + (section === "calls" ? " 次调用" : " 条记录")
              : empty}
          </p>
          {section === "timeline" ? (
            <ExecutionTimeline points={current.items.filter((item) => "point_id" in item)} />
          ) : section === "calls" ? (
            <AttemptCalls
              key={pagination.page}
              calls={current.items.filter((item) => "run_id" in item)}
              paged={current.total_count > tracePageSize}
            />
          ) : (
            <ul className="divide-y divide-border">
              {current.items
                .filter((item) => "relation" in item || "prompts" in item)
                .map((item) => (
                  <li
                    key={"relation" in item ? item.relation + item.id : item.id}
                    className="min-w-0 space-y-1 px-4 py-3 first:pt-0"
                  >
                    {"relation" in item ? (
                      <Link
                        className="flex items-center gap-2 hover:text-accent"
                        to={"/tasks/" + item.id}
                      >
                        <span className="min-w-0 flex-1">
                          <span className="block font-medium text-ink">
                            {directions[item.relation]} · {taskTitle(item.kind, item.stage)}
                          </span>
                          <span title={item.id}>#{item.id.slice(0, 8)}</span>
                        </span>
                        <TaskStatusBadge state={item.state} />
                        <ChevronRight className="size-4 shrink-0" aria-hidden />
                      </Link>
                    ) : (
                      <RunRow run={item} />
                    )}
                  </li>
                ))}
            </ul>
          )}
        </div>
      )}
      <Pagination {...pagination.controls} />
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
