import { useQuery } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { getNotificationHealth } from "../api/notifications";
import { queryKeys } from "../api/queryKeys";
import { formatBeijingTime } from "./utils";

// 与 GET /notifications/health 的有效期一致。页面休眠或断网时旧的成功结果也会失效。
const HEALTH_WINDOW = 90_000;

// 仅在已认证的应用外壳中订阅一次。铃铛、系统状态与通知中心共用同一份核验结果和过期时间。
function useNotificationHealthQuery() {
  const query = useQuery({
    queryKey: queryKeys.notificationHealth,
    queryFn: ({ signal }) => getNotificationHealth(signal),
    refetchInterval: 30_000,
    retry: false,
  });
  const { data } = query;
  const [now, setNow] = useState(() => Date.now());
  const checked = data?.checked_at ? Date.parse(data.checked_at) : NaN;
  useEffect(() => {
    if (!Number.isFinite(checked)) return;
    const update = () => setNow(Date.now());
    const delay = checked + HEALTH_WINDOW + 1 - Date.now();
    const timer = window.setTimeout(update, Math.max(0, delay));
    document.addEventListener("visibilitychange", update);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [checked]);
  const stats =
    data &&
    [data.active, data.critical, data.unread].every(
      (count) => Number.isSafeInteger(count) && count >= 0,
    ) &&
    data.critical <= data.active
      ? data
      : undefined;
  const unknown =
    query.isError ||
    query.fetchStatus === "paused" ||
    !stats ||
    stats.status !== (stats.active ? "attention" : "ok") ||
    !Number.isFinite(checked) ||
    checked > query.dataUpdatedAt ||
    Math.max(now, query.dataUpdatedAt) - checked > HEALTH_WINDOW;
  const lastCheck =
    data?.checked_at && Number.isFinite(checked)
      ? `上次核验 ${formatBeijingTime(data.checked_at)}`
      : query.isLoading
        ? "正在读取巡检状态"
        : "暂无完整巡检时间";
  const state = query.isLoading ? "pending" : unknown ? "unknown" : stats.status;
  return { query, stats, state, lastCheck } as const;
}

const NotificationHealthContext = createContext<ReturnType<
  typeof useNotificationHealthQuery
> | null>(null);

export function NotificationHealthProvider({ children }: { children: ReactNode }) {
  const health = useNotificationHealthQuery();
  return <NotificationHealthContext value={health}>{children}</NotificationHealthContext>;
}

export function useNotificationHealth() {
  const health = useContext(NotificationHealthContext);
  if (!health) throw new Error("业务巡检须在应用外壳内读取");
  return health;
}
