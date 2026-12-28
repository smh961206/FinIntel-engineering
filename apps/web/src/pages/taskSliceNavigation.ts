import type { Task } from "../api/tasks";
import { visibleSession } from "./taskGuidance";
import { liveTaskHref } from "./taskPresentation";
import { readSessionFilter } from "./live/sessionTasks";

export function canTraceSlice(task: Task) {
  const sequence = task.context?.sequence;
  return (
    !!visibleSession(task) &&
    (task.kind === "live_segment.asr" || task.kind === "live_segment.correct") &&
    sequence != null &&
    Number.isSafeInteger(sequence) &&
    sequence >= 0
  );
}

// 只接受内部导航的任务、场次和分片标识。窗口起点不能当作原分片。
export function sliceReturn(state: unknown, task: Task) {
  if (!state || typeof state !== "object" || !("sliceOrigin" in state)) return null;
  const origin = state.sliceOrigin;
  if (
    !origin ||
    typeof origin !== "object" ||
    !("target" in origin) ||
    origin.target !== task.id ||
    !("session" in origin) ||
    typeof origin.session !== "string" ||
    origin.session !== visibleSession(task) ||
    !("source" in origin) ||
    typeof origin.source !== "string" ||
    !readSessionFilter(origin.source) ||
    origin.source === task.id ||
    !("sequence" in origin) ||
    typeof origin.sequence !== "number" ||
    !Number.isSafeInteger(origin.sequence) ||
    origin.sequence < 0 ||
    (canTraceSlice(task) && origin.sequence !== task.context?.sequence)
  )
    return null;
  return {
    source: origin.source,
    sequence: origin.sequence,
    to:
      "fromLive" in origin && origin.fromLive === true
        ? liveTaskHref(origin.source, origin.session)
        : "/tasks/" + origin.source,
  };
}

export function reopenSlice(state: unknown, id: string) {
  return !!state && typeof state === "object" && "openSlice" in state && state.openSlice === id;
}
