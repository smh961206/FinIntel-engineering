import { Pagination } from "./Pagination";
import { usePagination } from "../lib/usePagination";
import { Spinner } from "./ui/skeleton";
import { ChevronRight, Server } from "lucide-react";
import { runtimeMode, type Health, type Snapshot } from "../api/session";
import { cn, formatBeijingTime } from "../lib/utils";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogTitle,
  DialogDescription,
  DialogTrigger,
} from "./ui/dialog";

const componentNames: Record<string, string> = {
  liveness: "服务响应",
  config: "配置检查",
  runtime: "运行模式",
  database: "数据库",
  schema: "数据库版本",
  table_count: "数据表检查",
  business_runtime: "业务服务",
};

export function ServiceDetails({
  label,
  pending,
  health,
  budget,
}: {
  label: string;
  pending: boolean;
  health: Health | undefined;
  budget: Snapshot["budget"] | undefined;
}) {
  const pagination = usePagination(health?.components ?? [], "system.components.page", "", 10);
  return (
    <Dialog>
      <DialogTrigger asChild>
        <button
          type="button"
          title="查看系统组件"
          className="inline-flex shrink-0 items-center gap-1.5 rounded font-medium hover:text-accent"
        >
          {pending ? (
            <Spinner className="size-3.5 text-accent" />
          ) : (
            <span
              aria-hidden
              className={cn(
                "size-2 rounded-full",
                health?.status === "ok" ? "bg-success" : "bg-warning",
              )}
            />
          )}
          {label}
        </button>
      </DialogTrigger>
      <DialogContent variant="form">
        <DialogHeader>
          <DialogTitle icon={Server}>系统组件</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            {health ? "最近检查 " + formatBeijingTime(health.at) : label}
          </DialogDescription>
          {budget && budget.revision !== 0 && (
            <p className="mt-3 break-words text-sm text-secondary">
              今日已用 / 每日预算 {budget.day_spent} / {budget.daily_limit} {budget.currency}
            </p>
          )}
          {health && (
            <div className="mt-3">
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
        </DialogBody>
        <DialogFooter className="block border-t-0 p-0">
          <Pagination {...pagination.controls} />
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
