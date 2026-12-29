import { BillingAlertLink } from "../pages/settings/BillingAlerts";
import { CircleAlert, CircleCheck } from "lucide-react";
import { Link } from "react-router-dom";

import { useReadiness } from "../pages/settings/configReadiness";
import { cn } from "../lib/utils";

export function ConfigReadinessStatus({ serviceReady }: { serviceReady: boolean }) {
  const { label, billing } = useReadiness(serviceReady);
  const ready = label === "配置已核对";
  return (
    <>
      <BillingAlertLink data={billing} />
      <Link
        to="/settings/status"
        title="打开系统概况"
        aria-label={label}
        data-testid="config-readiness-trigger"
        className={cn(
          "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md px-1.5 text-xs text-secondary transition-colors hover:bg-surface-muted hover:text-accent focus-visible:outline-accent",
        )}
      >
        {ready ? (
          <CircleCheck aria-hidden className="size-4 text-success" />
        ) : (
          <CircleAlert aria-hidden className="size-4 text-warning" />
        )}
        <span className="hidden sm:inline">{label}</span>
        <span className="sm:hidden">{ready ? "已核对" : "配置"}</span>
      </Link>
    </>
  );
}
