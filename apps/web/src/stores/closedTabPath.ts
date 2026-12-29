import { readUsageScope, usageKeys, usageReturn } from "../pages/promptUsage";
import { readTaskFilters, taskFilterKeys } from "../pages/taskFilters";
import { readServiceTarget, settingsSections } from "../components/settingsNavigation";
import { navigationItems } from "../components/navigation";
import { taskStateLabels } from "../components/taskStatus";
import { readOverviewRange } from "../pages/live/overviewRange";
import { readSequenceFilter, readSessionFilter } from "../pages/live/sessionTasks";
import { isTaskKindGroup, isTaskStateFilter, taskKinds } from "../pages/taskPresentation";

const pages = new Set(navigationItems.map(({ path }) => path));
const details = new Set([
  "live",
  "creators",
  "tasks",
  "glossary",
  "prompts",
  "contents",
  "intelligence",
  "events",
  "research",
  "reports",
  "predictions",
]);
const settings = new Set<string>(settingsSections.map(({ key }) => "/settings/" + key));
const uuid = (value: string | null) => Boolean(readSessionFilter(value));

// 总览和普通「进行中」共用任务列表，只有显式来源才能隔离普通筛选。
export function isOverviewTaskScope(params: URLSearchParams): boolean {
  if (params.get("from") !== "overview" || params.get("state") !== "active") return false;
  const kind = params.get("kind");
  if (kind !== null && !isTaskKindGroup(kind) && !Object.hasOwn(taskKinds, kind)) return false;
  if (params.has("search") && params.get("search") !== "1") return false;
  // 其余来源、重复字段或额外参数一律拒绝。
  const advanced = readTaskFilters(params);
  return (
    advanced !== null &&
    params.size ===
      2 + Number(kind !== null) + Number(params.has("search")) + Object.keys(advanced).length
  );
}

/** 仅记录能完整恢复的站内范围。剥掉无效参数再打开可能把单场任务变成全部任务。 */
export function canReopenTab(path: string): boolean {
  if (path.length > 512 || /[\s#\\]/.test(path)) return false;
  const [page, query, extra] = path.split("?");
  if (!page || page === "/" || extra !== undefined) return false;
  const [, module, id] = page.split("/");
  const detail = !!module && details.has(module) && uuid(id ?? null) && page === `/${module}/${id}`;
  if (!detail && !pages.has(page) && !settings.has(page) && page !== "/contents/duplicates")
    return false;
  if (!query) return true;
  const params = new URLSearchParams(query);
  if (params.size !== new Set(params.keys()).size || params.toString() !== query) return false;
  const get = (key: string) => params.get(key);
  if (page === "/notifications")
    return (
      params.size === 1 && ["all", "unread", "active", "resolved"].includes(get("filter") ?? "")
    );
  if (page === "/settings/providers" || page === "/settings/runtime")
    return !!readServiceTarget(params);
  if (page === "/settings/storage") return query === "tab=backups";
  if (page === "/settings/platforms")
    return query === "platform=bilibili" || query === "platform=douyin";
  if (page === "/settings/billing")
    return (
      query === "tab=calls" ||
      query === "tab=unknown" ||
      (params.size === 1 && (uuid(get("task")) || uuid(get("reservation"))))
    );
  if (page === "/live")
    return (
      !!readOverviewRange(params) ||
      (params.size === 1 && (get("monitor") === "all" || uuid(get("monitor"))))
    );
  if (page === "/tasks") {
    const usage = readUsageScope(params);
    if (usage === null) return false;
    if (!usage && params.has("from")) return isOverviewTaskScope(params);
    if (!readTaskFilters(params)) return false;
    for (const [key, value] of params) {
      if (usage && usageKeys.includes(key)) continue;
      if (taskFilterKeys.some((name) => name === key)) continue;
      if (key === "live_session_id" && uuid(value)) continue;
      if (
        key === "picked" &&
        value === "1" &&
        params.has("live_session_id") &&
        !params.has("metric")
      )
        continue;
      if (key === "sequence" && params.has("live_session_id") && readSequenceFilter(value) !== null)
        continue;
      if (key === "state" && (isTaskStateFilter(value) || Object.hasOwn(taskStateLabels, value)))
        continue;
      if (key === "kind" && (isTaskKindGroup(value) || Object.hasOwn(taskKinds, value))) continue;
      if (key === "unrecovered" && value === "1") continue;
      return false;
    }
    return true;
  }
  if (module === "prompts" && usageReturn(params, id)) return true;
  const review = ["reviewTemplate", "reviewVersion", "reviewTask"].every((key) => uuid(get(key)));
  if (module === "tasks" && detail) {
    if (get("from") === "live") return params.size === 2 && uuid(get("live_session_id"));
    return (
      params.size === 4 &&
      review &&
      get("reviewTask") === id &&
      (get("from") === "review-directory" || get("from") === "review-template")
    );
  }
  return (
    module === "prompts" &&
    get("view") === "history" &&
    (params.size === 1 ||
      (params.size === 4 && review && (!detail || id === get("reviewTemplate"))))
  );
}
