import { queryOptions, useQueries } from "@tanstack/react-query";
import { useLocation } from "react-router-dom";
import { isProblemError, type ApiSchemas } from "../../api/client";
import { getTask, type Task } from "../../api/tasks";
import { queryKeys } from "../../api/queryKeys";
import { visibleSession } from "../taskGuidance";
import { liveResultTarget } from "../taskPresentation";
import { summaryReadIssue } from "./summaryState";
import { maxTaskSequence, readSessionFilter } from "./sessionTasks";

type Session = ApiSchemas["LiveSession"];
type TaskLocation = {
  taskOriginId?: unknown;
  taskSession?: unknown;
  taskStart?: unknown;
  taskSequence?: unknown;
  livePanel?: unknown;
  noticeSession?: unknown;
};

function validNumber(value: unknown, limit = Number.MAX_SAFE_INTEGER) {
  return (
    value == null ||
    (typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= limit)
  );
}

function sourceId(state: TaskLocation, sessionId: string) {
  if (
    state.taskSession !== sessionId ||
    !readSessionFilter(sessionId) ||
    state.noticeSession !== undefined ||
    typeof state.taskOriginId !== "string" ||
    !validNumber(state.taskStart) ||
    !validNumber(state.taskSequence, maxTaskSequence) ||
    (state.livePanel !== "总结" &&
      !((state.livePanel === "逐字稿" || state.livePanel === "时间轴") && state.taskStart != null))
  )
    return "";
  return readSessionFilter(state.taskOriginId);
}

export interface TaskResultOrigin {
  task?: Task;
  issue?: string;
  pending?: boolean;
  retry?: () => void;
}

export function useTaskResultOrigin(
  state: TaskLocation | null,
  session: Session | undefined,
  routeId: string,
): TaskResultOrigin | null {
  // 分章中间结果只导航到同场总结。只有显式来源才核对发布任务，不从场次或通知推断。
  const explicit = !!state && Object.hasOwn(state, "taskOriginId");
  const id = explicit && session?.id === routeId ? sourceId(state, routeId) : "";
  const { key: visit } = useLocation();
  const [query] = useQueries({
    queries: (id ? [id] : []).map((taskId) =>
      queryOptions({
        // 重复跳入同一场次时组件未必卸载。每次导航独立核验，沿用任务前缀接收失效事件。
        queryKey: [...queryKeys.task(taskId), "live-origin", routeId, session?.content_id, visit],
        gcTime: 0,
        queryFn: ({ signal }) => getTask(taskId, signal),
        refetchOnMount: "always",
        retry: false,
      }),
    ),
  });
  if (!explicit || !session) return null;
  if (!query) return { issue: "任务来源无效，已打开本场直播。" };
  // 详情可能仍在缓存内，必须等本次权限和归属复核完成后才可定位。
  if (query.isPending || (!query.isFetchedAfterMount && query.isFetching)) return { pending: true };
  if (query.isError) {
    if (isProblemError(query.error)) {
      if (query.error.status === 404) return { issue: "来源任务已清理或不存在，已打开本场直播。" };
      if (query.error.forbidden || query.error.unauthenticated)
        return { issue: "无权查看来源任务，已打开本场直播。" };
    }
    return { issue: "来源任务读取失败，暂时无法核对版本。", retry: () => void query.refetch() };
  }
  const task = query.data;
  if (
    task.id !== id ||
    visibleSession(task) !== session.id ||
    task.content_id !== session.content_id ||
    liveResultTarget(task)?.panel !== state.livePanel ||
    (task.context?.playback_start_ms ?? null) !== (state.taskStart ?? null) ||
    (task.context?.sequence ?? null) !== (state.taskSequence ?? null)
  )
    return { issue: "任务来源或定位信息与本场不符，未自动定位。" };
  return { task };
}

export function taskVersionMessage(
  task: Task,
  session: Session,
  line?: ApiSchemas["TranscriptSegment"],
  timeline?: ApiSchemas["Timeline"] | null,
  summary?: ApiSchemas["LiveTranscriptSummary"],
) {
  const ids = task.result_version_ids;
  const frozen = task.context?.result_detail?.version_id;
  if (
    !Array.isArray(ids) ||
    ids.length !== 1 ||
    !readSessionFilter(ids[0] ?? null) ||
    (frozen != null && frozen !== ids[0])
  )
    return "任务缺少可核对的结果版本，请以任务详情为准。";
  if (task.kind === "live.summary") {
    // 总结 version 是正文摘要，不是结果版本 UUID。只核对当前发布任务。
    if (
      !summary ||
      summary.content_id !== session.content_id ||
      summary.session_id !== session.id ||
      !readSessionFilter(summary.task_id)
    )
      return "无法核对当前总结的发布任务。";
    const issue = summaryReadIssue(session, summary, false);
    if (issue) return issue;
    if (summary.task_id !== task.id) return "当前总结由其他任务发布，请返回任务详情查看原结果。";
    return "当前总结由这项任务发布。";
  }
  let version: string | null | undefined;
  let label: string;
  switch (task.kind) {
    case "live.topics":
      label = "时间轴";
      version = timeline?.content_id === session.content_id ? timeline.version_id : null;
      break;
    case "live_segment.asr":
      label = "原始转写";
      version = line?.raw_version_id;
      break;
    case "live_segment.correct":
      label = "校对";
      version = line?.corrected_version_id;
      break;
    case "transcript.reading_layout":
      label = "分段";
      version = line?.reading_breaks?.layout_version_id;
      break;
    default:
      return "无法核对当前结果版本。";
  }
  if (!readSessionFilter(version ?? null))
    return "无法核对当前" + label + "版本，请以任务详情为准。";
  if (version !== ids[0]) return "当前" + label + "版本与任务结果不同，请以任务详情为准。";
  if (task.kind === "live_segment.asr" && line?.corrected_version_id)
    return "原始转写版本一致，逐字稿显示当前校对稿。";
  return "当前" + label + "版本与任务结果一致。";
}
