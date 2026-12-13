import { cn } from "../../lib/utils";

export function Skeleton({ className }: { className?: string }) {
  return (
    <div
      aria-hidden="true"
      className={cn(
        "animate-pulse rounded-[4px] bg-surface-muted motion-reduce:animate-none",
        className,
      )}
    />
  );
}
