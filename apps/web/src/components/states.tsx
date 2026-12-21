import { AlertTriangle, Ban, CircleSlash2, Inbox, RefreshCw, Wrench } from "lucide-react";

import { Button } from "./ui/button";
import { ReadFailure } from "./ReadFailure";

export function EmptyState({
  title,
  compact = false,
  description,
  action,
}: {
  title: React.ReactNode;
  compact?: boolean;
  description?: React.ReactNode;
  action?: React.ReactNode;
}) {
  return (
    <div
      className={
        compact
          ? "flex min-h-28 flex-col items-center justify-center gap-2 p-4 text-center text-sm"
          : "flex min-h-52 flex-col items-center justify-center gap-3 p-6 text-center"
      }
    >
      <Inbox aria-hidden="true" className={compact ? "size-5 text-muted" : "size-7 text-muted"} />
      <div>
        {compact ? (
          <p role="status" className="text-secondary">
            {title}
          </p>
        ) : (
          <h2 className="font-semibold text-ink">{title}</h2>
        )}
        {description && <p className="mt-1 max-w-md text-sm text-secondary">{description}</p>}
      </div>
      {action}
    </div>
  );
}

export function ErrorState({
  title = "加载失败",
  description,
  onRetry,
  retrying,
}: {
  title?: string;
  description: string;
  onRetry?: () => void;
  retrying?: boolean;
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
        <Button onClick={onRetry} loading={!!retrying}>
          <RefreshCw aria-hidden="true" />
          重试
        </Button>
      ) : null}
    </div>
  );
}

export function RefreshWarning({
  label,
  query,
}: {
  label: string;
  query: { isRefetchError: boolean; isFetching: boolean; refetch: () => Promise<unknown> };
}) {
  if (!query.isRefetchError) return null;
  return (
    <div className="px-4 py-1">
      <ReadFailure
        name={label}
        stale
        retrying={query.isFetching}
        retry={() => void query.refetch()}
      />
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
    </div>
  );
}
