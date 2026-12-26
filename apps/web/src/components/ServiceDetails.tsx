import { ChevronRight, CircleAlert, CircleHelp, Server } from "lucide-react";
import { Link } from "react-router-dom";

import { runtimeMode, type Health } from "../api/session";
import { systemStatus, type ServiceState } from "../lib/systemStatus";
import { useNotificationHealth } from "../lib/useNotificationHealth";
import { usePagination } from "../lib/usePagination";
import { cn } from "../lib/utils";
import { Pagination } from "./Pagination";
import { StatusBadge } from "./ui/badge";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogTitle,
  DialogTrigger,
  DialogClose,
} from "./ui/dialog";
import { Spinner } from "./ui/skeleton";

const componentNames: Record<string, string> = {
  liveness: "服务响应",
  config: "配置检查",
  runtime: "运行模式",
  database: "数据库",
  schema: "数据库版本",
  table_count: "数据表检查",
  business_runtime: "业务服务",
};

const serviceSummary = {
  ok: { label: "正常", tone: "success" },
  degraded: { label: "服务异常", tone: "danger" },
  pending: { label: "检查中", tone: "neutral" },
  error: { label: "状态未知", tone: "warning" },
} as const;

export function ServiceDetails({
  service,
  health,
}: {
  service: ServiceState;
  health: Health | undefined;
}) {
  const { state, stats, lastCheck } = useNotificationHealth();
  const { tone, label } = systemStatus(service, state, stats);
  const inspection =
    state === "attention"
      ? ({ label: "存在异常", tone: stats?.critical ? "danger" : "warning" } as const)
      : serviceSummary[state === "unknown" ? "error" : state];
  const pagination = usePagination(health?.components ?? [], "system.components.page", "", 10);
  return (
    <Dialog>
      <DialogTrigger asChild>
        <button
          type="button"
          title="查看系统状态"
          className={cn(
            "inline-flex h-8 shrink-0 items-center gap-1.5 rounded font-medium tabular-nums hover:underline",
            tone === "danger" && "text-danger",
            (tone === "warning" || tone === "unknown") && "text-warning",
          )}
        >
          {tone === "pending" ? (
            <Spinner className="size-3.5 text-accent" />
          ) : tone === "success" ? (
            <span aria-hidden className="size-2 rounded-full bg-success" />
          ) : tone === "unknown" ? (
            <CircleHelp aria-hidden className="size-3.5" />
          ) : (
            <CircleAlert aria-hidden className="size-3.5" />
          )}
          {label}
        </button>
      </DialogTrigger>
      <DialogContent variant="form">
        <DialogHeader>
          <DialogTitle icon={Server}>系统状态</DialogTitle>
        </DialogHeader>
        <DialogBody className="space-y-5">
          <section aria-label="业务巡检" className="space-y-2">
            <div className="flex items-center justify-between gap-2 text-sm font-medium">
              <h3>业务巡检</h3>
              <StatusBadge tone={inspection.tone}>{inspection.label}</StatusBadge>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs tabular-nums text-secondary">
              <span>{lastCheck}</span>
              {stats && (
                <span>
                  {state === "unknown" && "上次记录 "}
                  {stats.active} 条未解除
                  {stats.critical > 0 && (
                    <span className="text-danger"> · {stats.critical} 条紧急</span>
                  )}
                </span>
              )}
            </div>
            <DialogClose asChild>
              <Link
                className="inline-flex items-center gap-0.5 rounded text-sm font-medium text-accent hover:underline"
                to="/notifications?filter=active"
              >
                查看未解除异常
                <ChevronRight aria-hidden className="size-4" />
              </Link>
            </DialogClose>
          </section>
          <section aria-label="基础服务" className="border-t border-border pt-4">
            <div className="mb-1 flex items-center justify-between gap-2 text-sm font-medium">
              <h3>基础服务</h3>
              <StatusBadge tone={serviceSummary[service].tone}>
                {serviceSummary[service].label}
              </StatusBadge>
            </div>
            {service === "error" && (
              <p className="mt-2 text-xs text-secondary">
                暂时无法读取基础服务状态，请稍后再查看。
              </p>
            )}
            {health && (
              <div>
                {pagination.items.map(({ name, status }) => {
                  const ok = status === "ok" || status.startsWith("ok:");
                  const mode = name === "runtime" ? runtimeMode(health) : null;
                  const label = ok
                    ? "正常"
                    : status.startsWith("ready:")
                      ? "就绪"
                      : mode === "auth"
                        ? "平台授权"
                        : mode === "fake"
                          ? "模拟环境"
                          : "查看详情";
                  return (
                    <details key={name} className="group border-b border-border last:border-0">
                      <summary className="flex cursor-pointer list-none items-center gap-1 py-2.5 text-sm text-secondary hover:text-ink">
                        <span className="mr-auto truncate">{componentNames[name] ?? name}</span>
                        <span
                          className={cn(
                            "shrink-0 text-xs",
                            ok || label === "就绪"
                              ? "text-success"
                              : label === "查看详情"
                                ? "text-warning"
                                : "text-secondary",
                          )}
                        >
                          {label}
                        </span>
                        <ChevronRight
                          className="size-3.5 shrink-0 text-muted group-open:rotate-90"
                          aria-hidden
                        />
                      </summary>
                      <p className="mb-2 break-all rounded-md bg-surface-muted p-2 font-mono text-xs text-secondary">
                        {name} · {status}
                      </p>
                    </details>
                  );
                })}
                {!health.components.length && <p className="text-sm text-muted">暂无组件信息</p>}
              </div>
            )}
          </section>
        </DialogBody>
        <DialogFooter className="block border-t-0 p-0">
          <Pagination {...pagination.controls} />
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
