import { Bell } from "lucide-react";
import { Link } from "react-router-dom";

import { useNotificationHealth } from "../lib/useNotificationHealth";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

function count(value: number) {
  return value > 99 ? "99+" : String(value);
}

export function NotificationStatus() {
  const { query, lastCheck, unknown } = useNotificationHealth(true);
  const { data } = query;
  const active = data?.active;
  const unread = data?.unread;
  const check = lastCheck ? `上次核验 ${lastCheck}` : "暂无核验时间";
  const pending = query.isLoading;
  const status = pending
    ? "巡检中"
    : unknown
      ? "状态未知"
      : active
        ? `异常 ${count(active)}`
        : "业务正常";
  const full = [
    pending ? "正在读取业务巡检" : unknown ? "业务状态未知" : "业务巡检",
    active != null && (!unknown || active > 0) ? `${active} 条未解除` : null,
    check,
  ]
    .filter(Boolean)
    .join("，");
  const label = `通知中心，${unread == null ? "未读数未知" : `${unread} 条未读`}`;
  return (
    <>
      <Link
        to="/notifications?filter=active"
        aria-label={full}
        title={full}
        className={cn(
          "flex h-10 shrink-0 flex-col items-end justify-center rounded-control px-1 text-xs leading-4 hover:bg-surface-muted",
          pending
            ? "text-muted"
            : unknown
              ? "text-warning"
              : data?.critical
                ? "text-danger"
                : active
                  ? "text-warning"
                  : "text-success",
        )}
      >
        <span className="flex items-center gap-1 font-medium">
          <span aria-hidden className="hidden size-1.5 rounded-full bg-current sm:inline" />
          {status}
        </span>
        {lastCheck && (
          <span className="text-muted tabular-nums">
            <span className="hidden lg:inline">上次核验 </span>
            {lastCheck.slice(-8)}
          </span>
        )}
      </Link>
      <Button asChild variant="ghost" size="iconCompact" className="relative">
        <Link to="/notifications" aria-label={label} title={label}>
          <Bell aria-hidden />
          {!!unread && (
            <span
              aria-hidden
              className="absolute -top-1 -right-1 grid min-h-4 min-w-4 place-items-center rounded-full bg-accent px-1 text-[10px] leading-4 font-semibold text-accent-foreground tabular-nums"
            >
              {count(unread)}
            </span>
          )}
        </Link>
      </Button>
    </>
  );
}
