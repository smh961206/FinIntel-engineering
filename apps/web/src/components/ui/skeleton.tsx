import { LoaderCircle } from "lucide-react";
import { cn } from "../../lib/utils";

export function Spinner({ className }: { className?: string }) {
  return (
    <LoaderCircle
      aria-hidden
      className={cn("size-4 shrink-0 motion-safe:animate-spin", className)}
    />
  );
}

export function InlineLoading({ label, className }: { label: string; className?: string }) {
  return (
    <span
      role="status"
      className={cn("inline-flex items-center gap-2 text-sm text-secondary", className)}
    >
      <Spinner className="text-accent" />
      {label}
    </span>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <span aria-hidden className={cn("fi-skeleton block h-3 rounded", className)} />;
}

// 只标记慢刷新，定时轮询不反复播报，也不挤动内容。
export function RefreshLine({ active }: { active: boolean }) {
  return active ? (
    <span
      aria-hidden
      className="fi-refresh fi-track pointer-events-none absolute inset-x-0 top-0 h-0.5"
    />
  ) : null;
}
