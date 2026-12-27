import { Bell, BellRing } from "lucide-react";
import { NavLink } from "react-router-dom";

import { displayCount } from "../lib/systemStatus";
import { useNotificationHealth } from "../lib/useNotificationHealth";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

export function NotificationBell() {
  const { stats, state } = useNotificationHealth();
  const { active, critical, unread } = stats ?? {};
  const label = [
    "通知中心",
    unread == null ? "未读数未知" : `${unread} 条未读`,
    state === "unknown" && "业务状态未知",
    active && `${active} 条未解除`,
    critical && `${critical} 条紧急`,
  ]
    .filter(Boolean)
    .join("，");
  // 角标只表示未读。即使已经全部读过，未解除的异常仍然有独立的图形和颜色。
  const Icon = active ? BellRing : Bell;
  const hint = active ? "角标显示未读数。标为已读不会解除异常。" : "查看异常和恢复记录。";
  return (
    <Button
      asChild
      variant="ghost"
      size="iconCompact"
      className={cn(
        "relative aria-[current=page]:bg-surface-muted",
        !!active &&
          (critical ? "text-danger hover:text-danger" : "text-warning hover:text-warning"),
      )}
    >
      <NavLink to="/notifications" aria-label={label} title={`${label}。${hint}`}>
        <Icon aria-hidden />
        {!!unread && (
          <span
            aria-hidden
            className="absolute -top-1 -right-1 grid min-h-4 min-w-4 place-items-center rounded-full bg-accent px-1 text-[10px] font-semibold text-accent-foreground tabular-nums"
          >
            {displayCount(unread)}
          </span>
        )}
      </NavLink>
    </Button>
  );
}
