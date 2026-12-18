import { CircleAlert, RefreshCw } from "lucide-react";
import { Button } from "../../components/ui/button";

type Props = {
  name: string;
  retry: () => void;
  retrying?: boolean;
  stale?: boolean;
  message?: string;
};

export function ReadFailure({ name, retry, retrying = false, stale, message }: Props) {
  return (
    <div role={stale ? "status" : "alert"} className="flex flex-wrap items-center gap-2 text-sm">
      <span className="flex min-w-0 items-start gap-2 text-secondary">
        <CircleAlert
          aria-hidden
          className={
            stale ? "mt-0.5 size-4 shrink-0 text-warning" : "mt-0.5 size-4 shrink-0 text-danger"
          }
        />
        {message ?? (stale ? "刷新失败，仍显示上次结果" : name + "读取失败")}
      </span>
      <Button
        size="compact"
        variant="secondary"
        aria-label={"重试" + name}
        loading={retrying}
        onClick={retry}
      >
        <RefreshCw aria-hidden className="size-3.5" />
        重试
      </Button>
    </div>
  );
}
