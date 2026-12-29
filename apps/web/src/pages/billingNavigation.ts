import { useLayoutStore } from "../stores/layoutStore";
import { readSessionFilter } from "./live/sessionTasks";
import { reviewAnchor, reviewTaskHref } from "./promptReviewNavigation";
import { liveTaskHref } from "./taskPresentation";

export function isBillingId(value: unknown): value is string {
  return typeof value === "string" && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(value);
}

// 仅把任务和预留的编号写入本次浏览记录，不携带任务详情或原地址。
export function reservationOrigin(taskId: string | undefined, reservation: string) {
  return isBillingId(taskId) && isBillingId(reservation)
    ? { billingTaskId: taskId, billingReservationId: reservation }
    : null;
}

export function reservationTask(origin: unknown, reservation: string) {
  return origin &&
    typeof origin === "object" &&
    "billingReservationId" in origin &&
    origin.billingReservationId === reservation &&
    "billingTaskId" in origin &&
    isBillingId(origin.billingTaskId)
    ? origin.billingTaskId
    : null;
}

// 定位目标只接受账单行带入的两个编号，最终以当前任务可见的调用明细为准。
export function billingCall(origin: unknown, taskId: string) {
  return origin &&
    typeof origin === "object" &&
    Object.keys(origin).length === 2 &&
    "billingReservationId" in origin &&
    isBillingId(origin.billingReservationId) &&
    reservationTask(origin, origin.billingReservationId) === taskId
    ? origin.billingReservationId
    : null;
}

// 仅复用同一任务标签的明确来源，重建白名单参数。返回后由任务详情核对场次或评测权限。
export function useTaskHref(taskId: string | null | undefined, requireOpen: boolean) {
  const path = isBillingId(taskId) ? "/tasks/" + taskId : null;
  const opened = useLayoutStore(
    (state) =>
      path && state.tabs.find((tab) => tab.path === path || tab.path.startsWith(path + "?"))?.path,
  );
  if (!taskId || !path || (requireOpen && !opened)) return null;
  if (!opened || opened === path) return path;
  const params = new URLSearchParams(opened.slice(path.length));
  const from = params.get("from");
  if (params.size === 2 && from === "live") {
    const session = readSessionFilter(params.get("live_session_id"));
    if (session) return liveTaskHref(taskId, session);
  }
  if (params.size === 4 && (from === "review-directory" || from === "review-template")) {
    const anchor = reviewAnchor(params);
    if (anchor?.task === taskId)
      return reviewTaskHref(taskId, anchor.template, anchor.version, from === "review-directory");
  }
  return path;
}

// 返回入口只复用仍打开的账单标签，不执行浏览记录传入的任意地址。
export function useBillReturn(origin: unknown, taskId: string) {
  const path = useLayoutStore(
    (state) =>
      state.tabs.find(
        (tab) => tab.path === "/settings/billing" || tab.path.startsWith("/settings/billing?"),
      )?.path,
  );
  if (!path) return null;
  const title =
    origin &&
    typeof origin === "object" &&
    Object.keys(origin).length === 1 &&
    "billingRow" in origin
      ? billingCall(origin.billingRow, taskId)
      : null;
  const reservation = title ?? billingCall(origin, taskId);
  if (!reservation) return null;
  const params = new URLSearchParams(path.split("?")[1]);
  if (
    params.size &&
    !(
      params.size === 1 &&
      (params.get("tab") === "calls" ||
        params.get("tab") === "unknown" ||
        params.get("task")?.toLowerCase() === taskId.toLowerCase() ||
        params.get("reservation")?.toLowerCase() === reservation.toLowerCase())
    )
  )
    return null;
  return {
    path,
    state: { ...reservationOrigin(taskId, reservation), billFocus: title ? "task" : "call" },
  };
}

export function billFocus(origin: unknown) {
  if (
    !origin ||
    typeof origin !== "object" ||
    !("billFocus" in origin) ||
    !("billingReservationId" in origin) ||
    !isBillingId(origin.billingReservationId) ||
    (origin.billFocus !== "task" && origin.billFocus !== "call")
  )
    return null;
  const task = reservationTask(origin, origin.billingReservationId);
  return task ? { task, reservation: origin.billingReservationId, link: origin.billFocus } : null;
}
