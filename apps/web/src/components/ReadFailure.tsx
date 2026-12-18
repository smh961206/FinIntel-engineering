import { CircleAlert, RefreshCw } from "lucide-react";
import { Button } from "./ui/button";
import { cn } from "../lib/utils";

type Props = {
  name: string;
  retry: () => void;
  retrying?: boolean;
  stale?: boolean;
  message?: string | undefined;
};

export function ReadFailure({ name, retry, retrying = false, stale = false, message }: Props) {
  const description = message ?? (stale ? "刷新失败，仍显示上次结果" : name + "读取失败");
  return (
    <div
      role={stale ? "status" : "alert"}
      className={cn("flex flex-wrap items-center gap-x-2 gap-y-1", stale ? "text-xs" : "text-sm")}
    >
      <span className="flex min-w-0 items-start gap-1.5 text-secondary">
        <CircleAlert
          aria-hidden
          className={cn("mt-0.5 shrink-0", stale ? "size-3.5 text-warning" : "size-4 text-danger")}
        />
        {stale ? (
          <span title={description}>
            {name}待更新<span className="text-muted"> · 上次结果</span>
            <span className="sr-only">，{description}</span>
          </span>
        ) : (
          description
        )}
      </span>
      <Button
        size="compact"
        variant={stale ? "ghost" : "secondary"}
        aria-label={"重试" + name}
        loading={retrying}
        className={stale ? "h-7 gap-1 px-1.5 text-accent" : undefined}
        onClick={retry}
      >
        <RefreshCw aria-hidden className="size-3.5" />
        重试
      </Button>
    </div>
  );
}
