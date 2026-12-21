import { cn } from "../lib/utils";
import { Skeleton, Spinner } from "./ui/skeleton";

export function SessionLoading({ label }: { label: string }) {
  return (
    <main className="fi-boot" role="status">
      <strong>
        <span aria-hidden>FI</span>FinIntel
      </strong>
      <span className="fi-track" aria-hidden />
      {label}
    </main>
  );
}

const titleWidths = ["w-24", "w-32", "w-20", "w-28"];

export function PanelLoading({ label }: { label: string }) {
  return <RowSkeletons label={label} layout="panel" rows={4} className="surface-panel min-w-0" />;
}

export function PageLoading() {
  return (
    <div className="fi-page-loading space-y-5">
      <div aria-hidden className="flex h-[60px] flex-col justify-center gap-3">
        <Skeleton className="h-6 w-32" />
        <Skeleton className="w-64 max-w-full" />
      </div>
      <PanelLoading label="正在加载页面…" />
    </div>
  );
}

export function RowSkeletons({
  label,
  rows = 3,
  layout = "compact",
  className,
}: {
  label: string;
  rows?: number;
  layout?: "compact" | "panel" | "live" | "creators" | "tasks" | "history";
  className?: string;
}) {
  const table = layout === "live" || layout === "creators" || layout === "tasks";
  return (
    <div role="status" aria-label={label} className={cn("divide-y divide-border", className)}>
      {layout === "panel" && (
        <div className="flex min-h-14 items-center gap-2 px-4 text-sm text-secondary">
          <Spinner className="text-accent" />
          {label}
        </div>
      )}
      {Array.from({ length: rows }, (_, i) => (
        <div
          key={i}
          aria-hidden
          className={cn(
            "flex min-w-0 flex-wrap items-center gap-3 px-4 py-3.5",
            layout === "tasks" && "py-4 sm:px-5",
            layout === "live" && "min-h-[70px] @max-[48rem]:min-h-[118px]",
            layout === "creators" && "sm:px-5",
          )}
        >
          {layout !== "history" && (
            <Skeleton
              className={cn(
                "size-9 shrink-0 rounded-full",
                layout === "panel" && "size-8 rounded-lg",
              )}
            />
          )}
          <div className="grid min-w-0 flex-1 grid-cols-1 gap-2.5">
            <Skeleton className={cn("max-w-full", titleWidths[i % titleWidths.length])} />
            <Skeleton className="h-2.5 w-3/5 max-w-52" />
          </div>
          {table && (
            <div
              className={cn(
                "order-last flex w-full items-center gap-4 py-1",
                layout === "live" && "@[48rem]:order-none @[48rem]:w-[48%]",
                layout === "creators" && "@[740px]:order-none @[740px]:w-[62%]",
                layout === "tasks" && "@[880px]:order-none @[880px]:w-[50%]",
              )}
            >
              <Skeleton className="h-2.5 flex-1" />
              <Skeleton className="h-2.5 flex-1" />
              <Skeleton className="h-2.5 flex-1" />
            </div>
          )}
          <Skeleton className="h-5 w-14 shrink-0 rounded-full" />
        </div>
      ))}
    </div>
  );
}

export function TextSkeleton({ label }: { label: string }) {
  return (
    <div role="status" aria-label={label} className="space-y-3 py-2">
      <Skeleton className="h-2.5 w-16" />
      <Skeleton className="w-4/5" />
      <Skeleton className="w-full" />
      <Skeleton className="w-3/5" />
    </div>
  );
}

export function DetailSkeleton({
  label,
  layout,
}: {
  label: string;
  layout: "creator" | "task" | "live";
}) {
  return (
    <div role="status" aria-label={label} className="space-y-5">
      {layout !== "live" && (
        <div className="flex items-center gap-3">
          <Skeleton className="size-13 shrink-0 rounded-full" />
          <div className="min-w-0 flex-1 space-y-3">
            <Skeleton className="h-5 w-32 max-w-full" />
            <Skeleton className="w-44 max-w-full" />
          </div>
          <Skeleton className="h-9 w-20 rounded-md" />
        </div>
      )}
      <div className={cn("grid grid-cols-1 gap-4", layout !== "live" && "@3xl:grid-cols-2")}>
        {Array.from({ length: layout === "live" ? 1 : 2 }, (_, index) => (
          <div key={index} className="surface-panel min-w-0 space-y-4 p-4">
            <div className="flex min-w-0 items-center gap-3">
              <Skeleton className="size-9 shrink-0 rounded-full" />
              <div className="min-w-0 flex-1 space-y-2">
                <Skeleton className="w-24 max-w-full" />
                <Skeleton className="h-2.5 w-40 max-w-full" />
              </div>
              <Skeleton className="h-5 w-14 rounded-full" />
            </div>
            {layout !== "live" && (
              <>
                <Skeleton className="h-9" />
                <Skeleton className="w-2/3" />
              </>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
