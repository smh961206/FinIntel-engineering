import { useEffect, useState } from "react";
import { Wifi, WifiOff } from "lucide-react";
import { Spinner } from "./ui/skeleton";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "./ui/dialog";
import { sseLabels } from "../sse/labels";
import { type SseStatus } from "../sse/SseCoordinator";
import { formatBeijingTime } from "../lib/utils";

const detailDelayMs = 8000;

export function RealtimeStatus({
  status,
  lastEventAt,
}: {
  status: SseStatus;
  lastEventAt: string | null;
}) {
  const online = status === "connected";
  const needsSession = status === "session_required";
  const waiting = !online && !needsSession;
  const [prolonged, setProlonged] = useState(false);
  // 连接恢复、认证状态切换时结束本轮等待，下一次断线重新计时。
  if (!waiting && prolonged) setProlonged(false);
  useEffect(() => {
    if (!waiting) return;
    const timeout = window.setTimeout(() => setProlonged(true), detailDelayMs);
    return () => window.clearTimeout(timeout);
  }, [waiting]);

  const warning = waiting && prolonged;
  const label = warning ? "更新暂缓" : sseLabels[status];

  if (!warning && !needsSession) {
    return (
      <span
        role="status"
        title={label}
        className="inline-flex shrink-0 items-center gap-1.5 text-secondary"
      >
        {online ? (
          <Wifi aria-hidden className="size-4 text-success" />
        ) : (
          <Spinner className="size-3.5 text-muted" />
        )}
        <span className="max-[360px]:sr-only">{label}</span>
      </span>
    );
  }

  return (
    <Dialog>
      <DialogTrigger asChild>
        <button
          type="button"
          title={`${label} · 查看实时更新说明`}
          className="inline-flex shrink-0 items-center gap-1.5 rounded text-warning hover:underline"
        >
          <WifiOff aria-hidden className="size-4 shrink-0" />
          <span aria-live="polite" className="max-[360px]:sr-only">
            {label}
          </span>
        </button>
      </DialogTrigger>
      <DialogContent variant="confirm">
        <DialogHeader>
          <DialogTitle icon={WifiOff}>实时更新说明</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription className="mt-3 leading-relaxed">
            {needsSession
              ? "等待重新认证后恢复实时更新。"
              : "实时数据暂未同步，系统正在尝试恢复连接。连接恢复后会继续更新。"}
          </DialogDescription>
          <p className="mt-2 text-sm leading-relaxed text-secondary">
            页面保留已加载的内容。直播和录制状态可能有延迟。
          </p>
          {lastEventAt && (
            <p className="mt-3 text-xs tabular-nums text-muted">
              上次收到实时事件 {formatBeijingTime(lastEventAt)}
            </p>
          )}
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
