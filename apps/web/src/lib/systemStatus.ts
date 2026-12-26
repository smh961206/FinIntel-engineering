import type { ApiSchemas } from "../api/client";

export type ServiceState = "ok" | "degraded" | "pending" | "error";
export type InspectionState = ApiSchemas["NotificationHealth"]["status"] | "pending";

export function displayCount(value: number) {
  return value > 99 ? "99+" : String(value);
}

// 汇总仅供展示。配置与平台授权仍按基础服务的就绪状态决定是否可用。
export function systemStatus(
  service: ServiceState,
  inspection: InspectionState,
  stats?: ApiSchemas["NotificationHealth"],
) {
  if (service === "degraded") return { label: "服务异常", tone: "danger" } as const;
  if (service === "error" || inspection === "unknown")
    return { label: "状态未知", tone: "unknown" } as const;
  if (stats?.active)
    return {
      label: `业务异常 ${displayCount(stats.active)}`,
      tone: stats.critical ? "danger" : "warning",
    } as const;
  if (service === "pending" || inspection === "pending")
    return { label: "检查中", tone: "pending" } as const;
  if (inspection !== "ok" || stats?.active !== 0)
    return { label: "状态未知", tone: "unknown" } as const;
  return { label: "系统正常", tone: "success" } as const;
}
