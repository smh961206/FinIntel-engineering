import { validDay } from "../lib/beijingDay";
import { useSyncExternalStore } from "react";
import type { ApiSchemas } from "../api/client";
import type { TaskListQuery } from "../api/tasks";
import { platform } from "./creatorConfig";
import { readSessionFilter, liveMetrics, type LiveMetric } from "./live/sessionTasks";

export type TaskSort = ApiSchemas["TaskSort"];
export const taskSortLabels = {
  created: "创建时间从新到旧",
  updated: "更新时间从新到旧",
  state: "按状态排列",
  duration: "最近执行耗时从长到短",
  cost: "人民币费用从高到低",
} satisfies Record<TaskSort, string>;

export function readTaskSort(value: string): TaskSort {
  return typeof value === "string" && Object.hasOwn(taskSortLabels, value)
    ? (value as TaskSort)
    : "created";
}

export const taskPeriods = { today: "今天", yesterday: "昨天", week: "近七天" };
export type TaskPeriod = keyof typeof taskPeriods;
export type TaskFocus = Exclude<NonNullable<TaskListQuery["focus"]>, "partial">;
export const taskFocusLabels = {
  active: "进行中",
  waiting: "等待中",
  attention: "需要处理",
  completed_today: "今日完成",
} satisfies Record<TaskFocus, string>;

export const taskBillingStates = {
  reserved: "已预留",
  submitted: "调用中",
  unknown: "待对账",
  settled: "已结算",
  released: "已释放",
} satisfies Record<NonNullable<TaskListQuery["billing_state"]>, string>;

// 只允许当前正式运行配置已有的模型编号进入可恢复地址，不接收自由文本。
type Model = ApiSchemas["ExternalRuntimeServiceValues"]["model_id"];
export const taskModels = {
  "deepseek-tools-asr": "DeepSeek ASR",
  "deepseek-flash": "DeepSeek Flash",
  "deepseek-v4-pro": "DeepSeek Pro",
} satisfies Record<Model, string>;

export type TaskFilters = Pick<
  TaskListQuery,
  "platform" | "account_id" | "billing_state" | "prompt_version_id" | "glossary_version_id"
> & {
  focus?: TaskFocus | "partial";
  metric?: LiveMetric;
  model_id?: Model;
  period?: TaskPeriod;
  created_from?: string;
  created_to?: string;
};

export const taskFilterKeys = [
  "period",
  "created_from",
  "created_to",
  "platform",
  "account_id",
  "model_id",
  "billing_state",
  "prompt_version_id",
  "glossary_version_id",
  "focus",
  "metric",
] as const satisfies readonly (keyof TaskFilters)[];

const dayMs = 86_400_000;
const offset = 8 * 60 * 60 * 1000;
function beijingDay() {
  return new Date(Date.now() + offset).toISOString().slice(0, 10);
}

function watchBeijingDay(onChange: () => void) {
  let timer: number;
  function refresh() {
    window.clearTimeout(timer);
    onChange();
    timer = window.setTimeout(refresh, dayMs - ((Date.now() + offset) % dayMs));
  }
  refresh();
  window.addEventListener("pageshow", refresh);
  document.addEventListener("visibilitychange", refresh);
  return () => {
    window.clearTimeout(timer);
    window.removeEventListener("pageshow", refresh);
    document.removeEventListener("visibilitychange", refresh);
  };
}

// 应用条件时也要读取当前业务日，避免后台限时导致零点定时器尚未执行。
export function useTaskToday() {
  return useSyncExternalStore(watchBeijingDay, beijingDay);
}

const options = {
  period: taskPeriods,
  platform,
  model_id: taskModels,
  billing_state: taskBillingStates,
  focus: taskFocusLabels,
  metric: liveMetrics,
};

// 地址、标签恢复与来源快照使用同一校验。一个条件无效也不能静默退回无条件查询。
export function readTaskFilters(params: URLSearchParams): TaskFilters | null {
  const result: TaskFilters = {};
  for (const key of taskFilterKeys) {
    const values = params.getAll(key);
    if (!values.length) continue;
    const [value] = values;
    if (values.length !== 1 || !value) return null;
    // 历史摘要仍按服务端待核验投影取交集，不再提供独立统计按钮。
    if (key === "focus" && value === "partial") {
      result.focus = value;
      continue;
    }
    if (key === "created_from" || key === "created_to") {
      if (!validDay(value)) return null;
    } else if (
      key === "account_id" ||
      key === "prompt_version_id" ||
      key === "glossary_version_id"
    ) {
      if (!readSessionFilter(value)) return null;
    } else if (!Object.hasOwn(options[key], value)) return null;
    Object.assign(result, { [key]: value });
  }
  const { period, created_from, created_to } = result;
  if (period && (created_from || created_to)) return null;
  if (created_from && created_to && created_from > created_to) return null;
  return result;
}

// 仅在用户选择移除无效条件后调用，避免一个错误参数带走有效的筛选和来源。
export function removeInvalidTaskFilters(params: URLSearchParams) {
  params.delete("created_before");
  if (params.getAll("state").length > 1) params.delete("state");
  for (const key of taskFilterKeys) {
    if (!params.has(key)) continue;
    const single = new URLSearchParams();
    for (const value of params.getAll(key)) single.append(key, value);
    if (!readTaskFilters(single)) params.delete(key);
  }
  // 剩余无效情况只有相对日期和绝对日期冲突，或日期倒置。
  if (!readTaskFilters(params)) {
    params.delete("period");
    params.delete("created_from");
    params.delete("created_to");
  }
}

export function writeTaskFilters(params: URLSearchParams, filters: TaskFilters) {
  for (const key of taskFilterKeys) {
    const value = filters[key];
    if (value) params.set(key, value);
    else params.delete(key);
  }
}

function boundary(day: string, shift = 0) {
  return new Date(Date.parse(day) - offset + shift * dayMs).toISOString();
}

export function taskFilterQuery(filters: TaskFilters, today: string) {
  const { period, created_from, created_to, metric, ...rest } = filters;
  return {
    ...rest,
    ...(metric ? { q: liveMetrics[metric] } : {}),
    ...(period
      ? {
          created_from: boundary(today, period === "week" ? -6 : period === "yesterday" ? -1 : 0),
          created_before: boundary(today, period === "yesterday" ? 0 : 1),
        }
      : {
          ...(created_from ? { created_from: boundary(created_from) } : {}),
          ...(created_to ? { created_before: boundary(created_to, 1) } : {}),
        }),
  } satisfies TaskListQuery;
}

export function taskPageScope(
  base: readonly unknown[],
  filters: TaskFilters,
  today: string,
  sort: TaskSort = "created",
) {
  if (sort !== "created") base = [...base, sort];
  // 无高级条件时保持旧版标签的分页标识。
  if (!Object.keys(filters).length) return JSON.stringify(base);
  return JSON.stringify([
    ...base,
    taskFilterQuery(filters, today),
    filters.focus === "completed_today" ? today : null,
  ]);
}

export function taskChips(filters: TaskFilters) {
  const chips: { keys: (keyof TaskFilters)[]; label: string; hint: string }[] = [];
  const {
    period,
    created_from: from,
    created_to: to,
    account_id,
    model_id,
    billing_state,
    prompt_version_id,
    glossary_version_id,
    focus,
  } = filters;
  if (period || from || to) {
    const date = period
      ? taskPeriods[period]
      : from && from === to
        ? from
        : (from || "不限") + " 至 " + (to || "不限");
    chips.push({
      keys: ["period", "created_from", "created_to"],
      label: "创建于 " + date,
      hint: "清除创建日期（北京时间）",
    });
  }
  if (filters.platform)
    chips.push({ keys: ["platform"], label: platform[filters.platform], hint: "清除直播平台" });
  if (model_id)
    chips.push({ keys: ["model_id"], label: taskModels[model_id], hint: "清除模型 " + model_id });
  if (billing_state)
    chips.push({
      keys: ["billing_state"],
      label: "费用 " + taskBillingStates[billing_state],
      hint: "清除费用状态",
    });
  if (filters.metric)
    chips.push({ keys: ["metric"], label: liveMetrics[filters.metric], hint: "清除直播计数条件" });
  if (focus)
    chips.push({
      keys: ["focus"],
      label: focus === "partial" ? "待核验" : "摘要 " + taskFocusLabels[focus],
      hint: "清除摘要条件",
    });
  for (const [key, label, id] of [
    ["account_id", "账号", account_id],
    ["prompt_version_id", "提示词版本", prompt_version_id],
    ["glossary_version_id", "词库版本", glossary_version_id],
  ] as const) {
    if (id)
      chips.push({
        keys: [key],
        label: label + " #" + id.slice(0, 8),
        hint: "清除" + label + " " + id,
      });
  }
  return chips;
}

export function hasSummary(
  value: ApiSchemas["TaskSummary"] | undefined,
): value is ApiSchemas["TaskSummary"] {
  return (
    !!value &&
    (Object.keys(taskFocusLabels) as TaskFocus[]).every(
      (key) => Number.isSafeInteger(value[key]) && value[key] >= 0,
    )
  );
}
