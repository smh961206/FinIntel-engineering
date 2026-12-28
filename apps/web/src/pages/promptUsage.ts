import type { TaskPage } from "../api/tasks";
import { taskFilterKeys } from "./taskFilters";
import { readSessionFilter } from "./live/sessionTasks";

export type PromptUsage = NonNullable<TaskPage["prompt_usage"]>;
export type PromptView = "editor" | "compare" | "preview" | "history";
export const usageChoices = [
  ["production", "正式使用"],
  ["review", "评测任务"],
] as const satisfies readonly (readonly [PromptUsage, string])[];

const anchorKeys = ["usageTemplate", "usageVersion", "usageView"];
export const usageKeys = [...anchorKeys, "from", "prompt_usage"];

const allowedKeys = new Set([
  ...usageKeys,
  ...taskFilterKeys,
  "live_session_id",
  "picked",
  "sequence",
  "kind",
  "state",
  "unrecovered",
]);

function readAnchor(params: URLSearchParams) {
  const template = readSessionFilter(params.get("usageTemplate"));
  const version = readSessionFilter(params.get("usageVersion"));
  const view = params.get("usageView");
  if (
    !template ||
    !version ||
    (view !== "editor" && view !== "compare" && view !== "preview" && view !== "history")
  )
    return null;
  return { template, version, view } as const;
}

export function usageReturn(params: URLSearchParams, id?: string) {
  const anchor = readAnchor(params);
  return params.size === anchorKeys.length && anchor && (!id || id === anchor.template)
    ? anchor
    : null;
}

export function usageParams(template: string, version: string, view: PromptView) {
  return { usageTemplate: template, usageVersion: version, usageView: view };
}

// 缺字段、重复来源或同时指定另一高级版本都不能回退到普通查询。
export function readUsageScope(params: URLSearchParams) {
  if (
    !usageKeys.some((k) => k !== "from" && params.has(k)) &&
    !params.get("from")?.startsWith("prompt-")
  )
    return undefined;
  const anchor = readAnchor(params);
  const from = params.get("from");
  const usage = params.get("prompt_usage");
  if (
    !anchor ||
    (from !== "prompt-template" && from !== "prompt-directory") ||
    (usage !== "production" && usage !== "review") ||
    usageKeys.some((k) => params.getAll(k).length !== 1) ||
    [...params.keys()].some((key) => !allowedKeys.has(key)) ||
    params.has("prompt_version_id") ||
    params.has("metric") ||
    params.has("live_session_id") !== params.has("picked")
  )
    return null;
  const path = from === "prompt-directory" ? "/prompts" : "/prompts/" + anchor.template;
  return {
    ...anchor,
    usage,
    path:
      path +
      "?" +
      new URLSearchParams(usageParams(anchor.template, anchor.version, anchor.view)).toString(),
  } as const;
}
export type UsageScope = NonNullable<ReturnType<typeof readUsageScope>>;
