import {
  visibleSession,
  isPlatformAuth,
  needsReconciliation,
  taskDisplayState,
  safeErrorCode,
} from "./taskGuidance";
import type { ApiSchemas } from "../api/client";
import { readSessionFilter } from "./live/sessionTasks";
import type { Task } from "../api/tasks";
import { formatBeijingTime } from "../lib/utils";

export const taskStateLabels: Record<Task["state"], string> = {
  PENDING: "等待登记",
  QUEUED: "排队中",
  RUNNING: "运行中",
  WAITING_DEPENDENCY: "等待依赖",
  WAITING_BUDGET: "等待预算",
  WAITING_AUTH: "等待授权",
  RETRY_WAITING: "重试等待",
  PARTIAL_SUCCESS: "待核验",
  FAILED: "失败",
  CANCELLED: "已取消",
  SUCCESS: "成功",
};

export const taskCenterLabels = {
  ...taskStateLabels,
  SUCCESS: "已完成",
  RECONCILE: "待对账",
  BILLING_PENDING: "费用待核",
  DELIVERY_PENDING: "交付待核",
  DELIVERED_PENDING: "已补交待核",
  OTHER_PENDING: "其他待核",
  RECOVERED: "已恢复",
  MANUALLY_CLOSED: "已人工结案",
  ARCHIVED: "已归档",
  SOURCE_LOST: "源文件已删除",
  REPLACED: "已替代",
  UNDELIVERED: "未交付",
};

export const controlLabels = {
  none: "—",
  pause_requested: "暂停中",
  paused: "已暂停",
  cancel_requested: "取消中",
} satisfies Record<Task["control"], string>;

export const taskKinds: Record<string, string> = {
  "runtime.fake": "运行时模拟任务",
  "ai.fake": "AI 模拟任务",
  "prompt.test": "提示词样本回放",
  "prompt.test.correction": "逐字稿校对 A/B 评测",
  "prompt.test.reading": "语义分段 A/B 评测",
  "prompt.test.topics": "实时主题时间轴 A/B 评测",
  "prompt.test.summary": "下播整场总结 A/B 评测",
  "prompt.test.partial_report": "阶段报告 A/B 评测",
  "live_segment.asr": "直播转写",
  "live_segment.correct": "逐字稿校对",
  "transcript.reading_layout": "语义分段",
  "live.topics": "实时主题时间轴",
  "live.summary": "下播整场总结",
  "live_segment.classify_entities": "财经实体识别",
  "live.partial_report": "阶段报告",
  "live.partial_report.index": "报告索引",
};

// 兼容尚未返回 stage 的旧接口与缓存响应；新接口由后台按提示词输入归类。
const legacyTaskKinds: Record<string, string> = {
  "live.analysis": "主题与整场总结",
  "timeline.delta": "实时主题时间轴",
};

export function taskTitle(kind: string, stage?: string | null) {
  const key = stage || kind;
  return taskKinds[key] ?? legacyTaskKinds[key] ?? key;
}

export function taskDuration(ms: number | null | undefined) {
  if (ms == null || !Number.isSafeInteger(ms) || ms < 0) return null;
  return ms < 1000 ? `${ms} 毫秒` : `${ms / 1000} 秒`;
}

export function taskKindTitle(task: Pick<Task, "kind" | "stage">) {
  return taskTitle(task.kind, task.stage);
}

export function isPromptReviewKind(kind?: string | null) {
  return !!kind && (kind === "prompt.test" || kind.startsWith("prompt.test."));
}

export function isPromptReplayKind(kind?: string | null) {
  return kind === "prompt.test";
}

export function isAuxiliaryTaskKind(kind?: string | null) {
  return (
    taskKindGroups.find((group) => group.id === "support")?.kinds.some((item) => item === kind) ??
    false
  );
}

export function liveTaskHref(taskId: string, sessionId: string) {
  const query = new URLSearchParams({ from: "live", live_session_id: sessionId });
  return `/tasks/${encodeURIComponent(taskId)}?${query.toString()}`;
}

export function hasStructuredSummaryResult(result: NonNullable<Task["context"]>["result_detail"]) {
  return !!(result?.title || result?.brief || result?.sections?.length);
}

/** 仅返回已有可核验目标的结果定位；没有目标时由直播标题承担来源导航。 */
export function liveResultTarget(task: Task) {
  const target =
    task.kind === "live.topics"
      ? { label: "定位时间轴", panel: "时间轴" }
      : task.kind === "live.summary"
        ? { label: "查看整场总结", panel: "总结" }
        : ["live_segment.asr", "live_segment.correct", "transcript.reading_layout"].includes(
              task.kind,
            )
          ? { label: "定位分片", panel: "逐字稿" }
          : null;
  if (!target) return null;
  const available =
    task.kind === "live.summary"
      ? hasStructuredSummaryResult(task.context?.result_detail) &&
        task.result_version_ids.length === 1 &&
        !!readSessionFilter(task.result_version_ids[0] ?? null) &&
        task.context?.result_detail?.version_id === task.result_version_ids[0]
      : task.context?.playback_start_ms != null;
  return available ? target : null;
}

// 正式发布任务保留来源，供直播页核对当前版本；中间产出仅定位同场页签。
export function taskLiveLink(task: Task, summary?: ApiSchemas["LiveTranscriptSummary"] | null) {
  const session = visibleSession(task);
  if (!session) return null;
  const target = liveResultTarget(task);
  if (task.kind === "live.summary") {
    if (
      !summary ||
      summary.content_id !== task.content_id ||
      summary.session_id !== session ||
      !readSessionFilter(summary.task_id) ||
      !summary.version ||
      !summary.title ||
      !(summary.brief.text.trim() || summary.sections.some((section) => section.text.trim()))
    )
      return null;
    if (!target) {
      if (
        task.result_version_ids.length ||
        task.context?.result_detail?.version_id != null ||
        summary.task_id === task.id
      )
        return null;
      return { label: "查看整场总结", state: { taskSession: session, livePanel: "总结" } };
    }
  }
  if (!target) return null;
  return {
    label: target.label,
    state: {
      taskSession: session,
      taskOriginId: task.id,
      taskStart: task.context?.playback_start_ms,
      taskSequence: task.context?.sequence ?? undefined,
      livePanel: target.panel,
    },
  };
}

export function registeredResultLabel(kind: string, count: number) {
  switch (kind) {
    case "live_segment.asr":
      return `已登记 ${count} 个原始转写版本`;
    case "live_segment.correct":
      return `已登记 ${count} 个校对版本`;
    case "transcript.reading_layout":
      return `已登记 ${count} 个语义分段版本`;
    case "live.topics":
      return `已登记 ${count} 个时间轴版本`;
    case "live.summary":
      return `已登记 ${count} 个总结版本`;
    case "live_segment.classify_entities":
      return `已登记 ${count} 个实体关联版本`;
    case "live.partial_report":
      return `已登记 ${count} 个阶段报告版本`;
    case "live.partial_report.index":
      return `已登记 ${count} 个报告索引版本`;
    default:
      return `${count} 个已登记结果版本`;
  }
}

/** 提示词评测中的直播信息只表示样本来源；手工回放不伪造未关联的直播或博主。 */
export function promptReviewSourceLabel(
  kind: string,
  contentTitle?: string | null,
  creatorName?: string | null,
) {
  const title = contentTitle?.trim();
  const creator = creatorName?.trim();
  if (title || creator) return `评测样本：${[creator, title].filter(Boolean).join(" · ")}`;
  return kind === "prompt.test" ? "手工样本 · 未关联直播" : "未关联具体直播";
}

export const taskKindGroups = [
  {
    id: "live",
    label: "直播处理",
    kinds: [
      "live_segment.asr",
      "live_segment.correct",
      "transcript.reading_layout",
      "live.topics",
      "live.summary",
    ],
  },
  {
    id: "prompt",
    label: "提示词评测",
    kinds: [
      "prompt.test",
      "prompt.test.correction",
      "prompt.test.reading",
      "prompt.test.topics",
      "prompt.test.summary",
      "prompt.test.partial_report",
    ],
  },
  {
    id: "support",
    label: "辅助任务",
    kinds: ["live_segment.classify_entities", "live.partial_report", "live.partial_report.index"],
  },
] as const;

/** 离线手工回放不产生费用调用，费用页不把它列为可筛选类型。 */
export const billableTaskKindGroups = taskKindGroups.map((group) => ({
  ...group,
  kinds: group.kinds.filter((kind) => kind !== "prompt.test"),
}));

export type TaskKindGroup = (typeof taskKindGroups)[number]["id"];

export function isTaskKindGroup(value: string): value is TaskKindGroup {
  return taskKindGroups.some((group) => group.id === value);
}

export function taskKindsForFilter(value: string) {
  const group = taskKindGroups.find((item) => item.id === value);
  return group ? [...group.kinds] : value ? [value] : [];
}

export function taskSource(task: Task) {
  return task.context?.creator_name ?? "";
}

// true 和 false 分别是旧版类型分组和平铺，已保存的个人视图继续按原布局读取。
export type TaskLayout = "content" | boolean;

function sameTaskContext(previous: Task | undefined, task: Task, byContent: boolean) {
  return (
    !!previous &&
    !!task.content_id &&
    previous.content_id === task.content_id &&
    ((previous.stage ?? previous.kind) === (task.stage ?? task.kind) ||
      (byContent && !isPromptReviewKind(previous.kind) && !isPromptReviewKind(task.kind))) &&
    taskSource(previous) === taskSource(task) &&
    previous.context?.content_title === task.context?.content_title &&
    previous.context?.live_session_id === task.context?.live_session_id &&
    previous.context?.platform === task.context?.platform
  );
}

/** 仅对当前游标页分组，保留组首次出现顺序和组内原始顺序。 */
function groupPageTasks(tasks: Task[], byContent: boolean) {
  const groups: Task[][] = [];
  for (const task of tasks) {
    const group = groups.find(([first]) => sameTaskContext(first, task, byContent));
    if (group) group.push(task);
    else groups.push([task]);
  }
  return groups;
}

export interface TaskSection {
  items: Task[];
  id: string | null;
}

// 相邻的单条任务共用表头。仅多条任务组成的分组支持收展。
export function taskSections(tasks: Task[], grouped: TaskLayout) {
  const sections: TaskSection[] = [];
  for (const items of grouped
    ? groupPageTasks(tasks, grouped === "content")
    : tasks.map((task) => [task])) {
    const first = items[0];
    if (!first) continue;
    const previous = sections.at(-1);
    if (items.length === 1 && previous?.id === null) {
      previous.items.push(first);
      continue;
    }
    const id =
      items.length > 1
        ? JSON.stringify([
            grouped === "content" && !isPromptReviewKind(first.kind)
              ? "content"
              : (first.stage ?? first.kind),
            first.content_id,
            first.context?.live_session_id,
            first.context?.platform,
          ])
        : null;
    sections.push({ items, id });
  }
  return sections;
}

export function compactTaskRange(value: string) {
  const match = /^(\d{2,}):(\d{2}:\d{2})(?:\.\d+)?–(\d{2,}):(\d{2}:\d{2})(?:\.\d+)?$/.exec(value);
  if (!match) return value;
  const [, startHour, start, endHour, end] = match;
  // 不把同一秒内的不同端点显示成零时长。
  if (startHour === endHour && start === end) return value;
  return startHour === "00" && endHour === "00"
    ? `${start} – ${end}`
    : `${startHour}:${start} – ${endHour}:${end}`;
}

export function taskUpdateLabeler(now: Date) {
  const today = formatBeijingTime(now.toISOString()).slice(0, 10);
  const yesterday = formatBeijingTime(new Date(now.getTime() - 86400000).toISOString()).slice(
    0,
    10,
  );
  return (full: string) => {
    const date = full.slice(0, 10);
    if (date === today) return full.slice(11, 16);
    if (date === yesterday) return `昨天 ${full.slice(11, 16)}`;
    return date.slice(0, 4) === today.slice(0, 4) ? full.slice(5, 16) : date;
  };
}

export function hasAcceptedEdits(task: Task) {
  return (
    task.kind === "live_segment.correct" &&
    /^采纳 [1-9]\d* 处校对修改$/.test(task.context?.result_summary ?? "")
  );
}

export function compactTaskSummary(value: string) {
  if (value === "采纳 0 处校对修改") return "未采纳修改";
  return value.replace(/^采纳 (\d+) 处校对修改$/, "已采纳 $1 处修改");
}

export function taskPlatform(kind: string) {
  const parts = kind.toLowerCase().split(/[.:/_-]/);
  const bili = parts.includes("bilibili") || parts.includes("b站");
  const douyin = parts.includes("douyin") || parts.includes("抖音");
  if (bili === douyin) return null;
  return bili ? "bilibili" : "douyin";
}

export const taskStateFilters = [
  { id: "", label: "全部" },
  {
    id: "active",
    label: "进行中",
    states: [
      "PENDING",
      "QUEUED",
      "RUNNING",
      "WAITING_DEPENDENCY",
      "WAITING_BUDGET",
      "WAITING_AUTH",
      "RETRY_WAITING",
    ],
  },
  { id: "failed", label: "失败", states: ["FAILED"] },
  { id: "done", label: "已完成", states: ["SUCCESS"] },
  { id: "cancelled", label: "已取消", states: ["CANCELLED"] },
] as const;

export type TaskStateFilter = (typeof taskStateFilters)[number]["id"];

export function retiredState(value: unknown) {
  return value === "partial" || value === "PARTIAL_SUCCESS" || value === "部分完成";
}

// 旧地址仍能重开，待核验只作精确条件，不增加常用状态分组。
export function isTaskStateFilter(
  value: string,
): value is TaskStateFilter | "partial" | "部分完成" {
  return (
    value === "partial" ||
    value === "部分完成" ||
    taskStateFilters.some((item) => item.id === value)
  );
}

export function taskStatesForFilter(value: string): Task["state"][] {
  if (!value) return [];
  if (retiredState(value)) return ["PARTIAL_SUCCESS"];
  const group = taskStateFilters.find((item) => item.id === value);
  if (group && "states" in group) return [...group.states];
  return [value as Task["state"]];
}

export function taskStateFilterGroup(value: string): TaskStateFilter {
  if (isTaskStateFilter(value) && value !== "partial" && value !== "部分完成") return value;
  for (const group of taskStateFilters) {
    if ("states" in group && (group.states as readonly string[]).includes(value)) return group.id;
  }
  return "";
}

export function taskScopeLabel(task: Task) {
  const scope = task.context?.scope;
  if (task.kind === "runtime.fake" && scope === "模拟场景 · 部分完成") return "模拟场景 · 输入缺失";
  return scope;
}

export function taskProgressLabel(task: Pick<Task, "progress" | "state">) {
  if (task.progress !== null) return `${Math.round(task.progress * 100)}%`;
  return task.state === "RUNNING" ? "进度未知" : "暂无进度";
}

export function taskAttemptLabel(attemptNo: number) {
  return attemptNo === 0 ? "尚未开始" : `${attemptNo} 次尝试`;
}

export const terminalTaskStates: readonly Task["state"][] = [
  "SUCCESS",
  "PARTIAL_SUCCESS",
  "FAILED",
  "CANCELLED",
];

const reasonLabels = new Map([
  ["creator_summary_reserve", "曾为下播总结预留费用。"],
  ["creator_session_limit", "历史任务达到原单场额度。"],
  ["creator_day_limit", "历史任务达到原博主日额度。"],
  ["creator_month_limit", "历史任务达到原博主月额度。"],
  ["system_day_limit", "历史任务达到原系统日额度。"],
  ["system_month_limit", "历史任务达到原系统月额度。"],
  ["daily_or_monthly_limit", "系统日或月预算不足。"],
  ["task_created", "任务已创建"],
  ["worker_running", "正在执行任务"],
  ["pause_requested", "已请求暂停"],
  ["user_paused", "用户已暂停任务"],
  ["user_resumed", "用户已恢复任务"],
  ["cancel_requested", "用户已请求取消"],
  ["input_superseded", "输入已更新，旧任务已停止执行。"],
  ["analysis_model_unavailable", "分析模型暂不可用"],
  ["platform_authorization_required", "平台需要重新验证授权"],
  ["PROVIDER_TIMEOUT", "服务响应超时"],
  ["AUDIO_MISSING", "音频不可用"],
  ["ASR_FAILED", "转写未取得可用结果"],
  ["CORRECTION_FAILED", "校对未取得可用结果"],
  ["ASR_CONFIG_CHANGED", "转写服务配置已变化"],
  ["ASR_INPUT_INVALID", "转写输入无效"],
  ["ASR_SEQUENCE_CONFLICT", "转写序号冲突"],
  ["ASR_NOT_AUTHORIZED", "转写场次未授权"],
  ["ASR_MEDIA_INVALID", "音频文件不可用"],
  ["READING_LAYOUT_STALE", "分段输入版本已变化"],
  ["READING_LAYOUT_INPUT_CHANGED", "逐字稿版本或音频缺口已变化，旧分段未生效"],
  ["READING_LAYOUT_INPUT_INVALID", "分段输入已失效或场次未授权"],
  ["READING_LAYOUT_FAILED", "语义分段未取得可用结果"],
  ["READING_LAYOUT_INVALID", "分段结果未通过校验"],
  ["PARTIAL_SUCCESS", "结果待核验"],
  ["FAILED", "处理失败"],
  ["CORRECTION_INPUT_INVALID", "校对输入无效"],
  ["CORRECTION_REFERENCE_INVALID", "校对结果引用无效"],
  ["CORRECTION_DECISION_INVALID", "校对结果未通过校验"],
  ["CORRECTION_OUTPUT_INCOMPLETE", "校对结果不完整"],
  ["INVALID_ANALYSIS", "分析输入或引用未通过校验"],
  ["SUMMARY_TRUNCATED", "总结输出达到长度上限"],
  ["ANALYSIS_FAILED", "分析未完成"],
  ["SUMMARY_CITATIONS_MISSING", "分章未引用全部原文，未通过校验"],
  ["EXECUTION_EXCEPTION", "任务执行异常"],
  ["PUBLICATION_FAILED", "结果发布失败"],
  ["PROMPT_NOT_PUBLISHED", "提示词尚未发布"],
  ["OUTPUT_SCHEMA_INVALID", "输出格式未通过校验"],
  ["PROVIDER_UNAUTHORIZED", "外部服务授权失败"],
  ["unknown_price", "服务价格未确认"],
  ["unknown_external_side_effect", "外部调用结果尚未确认"],
  ["awaiting_authorization", "等待平台授权验证"],
  ["platform_auth_verified", "平台授权已通过验证"],
  ["manual_retry", "用户已发起重试"],
  ["dependencies_ready", "依赖项已就绪"],
  ["success_dependencies_active", "正在等待前置任务完成"],
  ["success_dependency_not_successful", "前置任务未成功完成"],
]);

const controlDescriptions = {
  paused: "任务已暂停，恢复后将继续执行。",
  pause_requested: "已请求暂停，正在等待确认。",
  cancel_requested: "已请求取消，正在等待确认。",
};

// 进度和通知只展示已登记原因，任务详情另保留可核对的安全代码。
export function knownTaskReason(reason?: string | null) {
  return reason ? reasonLabels.get(reason) : undefined;
}

export function taskReasonLabel(reason?: string | null) {
  if (!reason) return null;
  return (
    knownTaskReason(reason) ??
    safeErrorCode(reason) ??
    (/^[\p{Script=Han}，。、；！？ ]{1,80}$/u.test(reason) ? reason : null)
  );
}

export function historyAvailable(task: Task) {
  return (
    !!task.context?.issue_history ||
    task.state === "FAILED" ||
    task.state === "RETRY_WAITING" ||
    taskDisplayState(task) === "REPLACED"
  );
}

export function successorFor(task: Task, error?: string | null) {
  const display = taskDisplayState(task, error);
  const session = visibleSession(task);
  const id = readSessionFilter(
    display === "REPLACED"
      ? (task.context?.replacement_task_id ?? null)
      : display === "RECOVERED" && session && task.context?.historical_state === "RECOVERED"
        ? (task.context.recovery_task_id ?? null)
        : null,
  );
  if (!id || id.toLowerCase() === task.id.toLowerCase()) return null;
  return { id, source: task.id, session };
}

export function recoveryReturn(state: unknown, task: Task) {
  if (!state || typeof state !== "object" || !("recoveryOrigin" in state)) return null;
  const origin = state.recoveryOrigin;
  if (
    !origin ||
    typeof origin !== "object" ||
    !("id" in origin) ||
    origin.id !== task.id ||
    !("source" in origin) ||
    typeof origin.source !== "string" ||
    !readSessionFilter(origin.source) ||
    origin.source.toLowerCase() === task.id.toLowerCase() ||
    !("session" in origin) ||
    origin.session !== visibleSession(task)
  )
    return null;
  return typeof origin.session === "string" && "fromLive" in origin && origin.fromLive === true
    ? liveTaskHref(origin.source, origin.session)
    : "/tasks/" + origin.source;
}

export function taskStatusInfo(task: Task, error?: string | null) {
  const terminal = terminalTaskStates.includes(task.state);
  const display = taskDisplayState(task, error);
  const completed = display === "SUCCESS";
  const historical =
    display === "RECOVERED" ||
    display === "REPLACED" ||
    display === "ARCHIVED" ||
    display === "MANUALLY_CLOSED";
  const retryDelivered = completed && task.context?.issue_history?.retry_succeeded === true;
  const impact =
    display === "MANUALLY_CLOSED"
      ? "已停止提醒。原调用结果未确认，费用按上限估算，原始失败与调用记录已保留。"
      : display === "RECOVERED"
        ? "原任务仍记为失败，后续已核实交付，无需重复提交。"
        : display === "REPLACED"
          ? "输入版本已变化，请查看新任务的结果。"
          : display === "ARCHIVED"
            ? "归档只改变关注状态，原有产出和费用记录保持不变。"
            : retryDelivered
              ? "重试后已交付"
              : null;
  const partialCoverage = task.outcome?.coverage_state === "PARTIAL";
  const failed = display === "FAILED" || display === "UNDELIVERED";
  const retry = task.state === "RETRY_WAITING" && task.control === "none";
  const reconcile = display !== "MANUALLY_CLOSED" && needsReconciliation(task, error);
  const controlled =
    !terminal && task.control !== "none" ? controlDescriptions[task.control] : null;
  const redundant =
    controlled &&
    ["pause_requested", "user_paused", "cancel_requested"].includes(task.reason ?? "");
  const reason =
    historical ||
    completed ||
    !task.reason ||
    redundant ||
    (reconcile && task.reason === "unknown_external_side_effect")
      ? null
      : taskReasonLabel(task.reason);
  const title =
    display === "MANUALLY_CLOSED"
      ? "已人工结案，交付未确认"
      : display === "BILLING_PENDING"
        ? "费用待核，尚有未结清的调用"
        : display === "DELIVERY_PENDING"
          ? "交付待核，尚未确认本次发布"
          : display === "OTHER_PENDING"
            ? "其他待核，需核实原调用结果"
            : display === "ARCHIVED"
              ? "异常已归档，原任务仍为失败"
              : display === "SOURCE_LOST"
                ? "转写失败，登记的源文件已删除"
                : display === "DELIVERED_PENDING" ||
                    (display === "RECONCILE" &&
                      task.context?.exception_status === "DELIVERED_PENDING")
                  ? "后续任务已交付，原调用结果仍待核对"
                  : display === "REPLACED"
                    ? "新任务已交付，旧任务已取消"
                    : display === "RECOVERED"
                      ? "历史失败已恢复"
                      : reconcile && (retry || terminal)
                        ? "外部调用结果尚未确认，需先人工核对。"
                        : completed
                          ? "材料覆盖说明"
                          : display === "UNDELIVERED"
                            ? "任务未交付"
                            : (controlled ?? taskStateDescription(task));
  return {
    display,
    historical,
    retryDelivered,
    impact,
    terminal,
    failed,
    retry,
    reconcile,
    controlled,
    reason,
    title,
    completed,
    partialCoverage,
  };
}

export const taskWaitConditions = {
  WAITING_DEPENDENCY: "前置任务完成后将继续执行。",
  WAITING_BUDGET: "任务正在等待费用条件满足，已登记的执行上下文会保留。",
  WAITING_AUTH: "任务正在等待授权或服务就绪。",
};

export function noticeWaitCondition(reason: string) {
  switch (reason) {
    case "PIPELINE_WAITING_AUTH":
      return taskWaitConditions.WAITING_AUTH;
    case "PIPELINE_WAITING_BUDGET":
      return taskWaitConditions.WAITING_BUDGET;
    case "PIPELINE_WAITING_DEPENDENCY":
      return taskWaitConditions.WAITING_DEPENDENCY;
    default:
      return null;
  }
}

function taskStateDescription(task: Task) {
  switch (task.state) {
    case "PENDING":
      return "任务已创建，正在完成登记。";
    case "QUEUED":
      return "任务已进入队列，等待执行资源。";
    case "RUNNING":
      return "任务正在后台执行，离开此页面不会中断。";
    case "WAITING_DEPENDENCY":
    case "WAITING_BUDGET":
      return taskWaitConditions[task.state];
    case "WAITING_AUTH":
      return isPlatformAuth(task)
        ? "完成对应的平台授权验证后将继续执行。"
        : taskWaitConditions.WAITING_AUTH;
    case "RETRY_WAITING":
      return "本次尝试未完成，正在等待系统重试。";
    case "PARTIAL_SUCCESS":
      return "任务结果待核验";
    case "SUCCESS":
      return "任务已完成，结果版本与执行记录均已保留。";
    case "FAILED":
      return "任务执行失败";
    case "CANCELLED":
      return "任务已取消，已有执行记录仍可查看。";
  }
}

export function safeResultUrl(value: string | null) {
  if (!value) return null;
  try {
    const url = new URL(value, window.location.origin);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}
