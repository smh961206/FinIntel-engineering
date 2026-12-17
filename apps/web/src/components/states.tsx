import {
  AlertTriangle,
  Ban,
  CircleSlash2,
  Inbox,
  LoaderCircle,
  RefreshCw,
  Wrench,
} from "lucide-react";

import { Button } from "./ui/button";
import { Skeleton } from "./ui/skeleton";

export function LoadingState({ label = "正在加载" }: { label?: string }) {
  return (
    <div
      role="status"
      className="surface-panel flex min-h-40 flex-col items-center justify-center gap-3 p-6 text-secondary"
    >
      <LoaderCircle aria-hidden="true" className="size-5 animate-spin text-accent" />
      <span>{label}</span>
    </div>
  );
}

export function TableLoadingState() {
  return (
    <div role="status" aria-label="正在加载任务" className="space-y-2 p-4">
      {Array.from({ length: 6 }, (_, index) => (
        <Skeleton key={index} className="h-10 w-full" />
      ))}
    </div>
  );
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex min-h-52 flex-col items-center justify-center gap-3 p-6 text-center">
      <Inbox aria-hidden="true" className="size-7 text-muted" />
      <div>
        <h2 className="font-semibold text-ink">{title}</h2>
        <p className="mt-1 max-w-md text-sm text-secondary">{description}</p>
      </div>
      {action}
    </div>
  );
}

export function ErrorState({
  title = "加载失败",
  description,
  onRetry,
}: {
  title?: string;
  description: string;
  onRetry?: () => void;
}) {
  return (
    <div
      role="alert"
      className="flex min-h-52 flex-col items-center justify-center gap-3 p-6 text-center"
    >
      <AlertTriangle aria-hidden="true" className="size-7 text-danger" />
      <div>
        <h2 className="font-semibold text-ink">{title}</h2>
        <p className="mt-1 max-w-lg text-sm text-secondary">{description}</p>
      </div>
      {onRetry !== undefined ? (
        <Button onClick={onRetry}>
          <RefreshCw aria-hidden="true" />
          重试
        </Button>
      ) : null}
    </div>
  );
}

export function ForbiddenState({ description }: { description: string }) {
  return (
    <div
      role="alert"
      className="flex min-h-52 flex-col items-center justify-center gap-3 p-6 text-center"
    >
      <Ban aria-hidden="true" className="size-7 text-warning" />
      <div>
        <h2 className="font-semibold text-ink">访问被拒绝</h2>
        <p className="mt-1 max-w-lg text-sm text-secondary">{description}</p>
      </div>
    </div>
  );
}

export function NotImplementedState({
  module,
  description,
  pageHeading = true,
}: {
  pageHeading?: boolean;
  module: string;
  description: string;
}) {
  return (
    <div className="surface-panel flex min-h-64 flex-col items-center justify-center gap-3 p-6 text-center">
      <CircleSlash2 aria-hidden="true" className="size-7 text-muted" />
      <div>
        {pageHeading ? (
          <h1 className="text-2xl leading-[1.3] font-semibold text-ink">{module}</h1>
        ) : (
          <h2 className="font-semibold">功能尚未接入</h2>
        )}
        <p className="mt-2 max-w-xl text-sm text-secondary">{description}</p>
      </div>
      <div className="mt-1 inline-flex items-center gap-2 rounded-full border border-border bg-surface-muted px-3 py-1 text-xs text-secondary">
        <Wrench aria-hidden="true" className="size-3.5" />
        未接入当前 M0-05 交付，不展示模拟统计
      </div>
    </div>
  );
}

export function NotFoundState({ title, description }: { title: string; description: string }) {
  return (
    <div className="flex min-h-64 flex-col items-center justify-center gap-3 p-6 text-center">
      <CircleSlash2 aria-hidden="true" className="size-7 text-muted" />
      <div>
        <h1 className="text-2xl leading-[1.3] font-semibold text-ink">{title}</h1>
        <p className="mt-2 max-w-xl text-sm text-secondary">{description}</p>
      </div>
      <a href="/" className="text-sm font-medium text-accent hover:underline">
        返回总览
      </a>
    </div>
  );
}
