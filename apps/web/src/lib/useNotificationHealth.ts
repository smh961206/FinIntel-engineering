import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { getNotificationHealth } from "../api/notifications";
import { queryKeys } from "../api/queryKeys";
import { formatBeijingTime } from "./utils";

// 与 GET /notifications/health 的有效期一致。页面休眠或断网时旧的成功结果也会失效。
const HEALTH_WINDOW = 90_000;

export function useNotificationHealth(poll = false) {
  const query = useQuery({
    queryKey: queryKeys.notificationHealth,
    queryFn: ({ signal }) => getNotificationHealth(signal),
    refetchInterval: poll ? 30000 : false,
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
  const unknown =
    query.isError ||
    query.fetchStatus === "paused" ||
    !data ||
    data.status === "unknown" ||
    !Number.isFinite(checked) ||
    Math.max(now, query.dataUpdatedAt) - checked > HEALTH_WINDOW;
  const lastCheck =
    data?.checked_at && Number.isFinite(checked) ? formatBeijingTime(data.checked_at) : null;
  return { query, unknown, lastCheck };
}
