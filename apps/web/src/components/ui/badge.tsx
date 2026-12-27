import type * as React from "react";

import { cn } from "../../lib/utils";

export function Badge({ className, ...props }: React.ComponentProps<"span">) {
  return (
    <span
      className={cn(
        "inline-flex min-h-5 items-center gap-1 rounded-full border border-border bg-surface-muted px-2 py-0.5 text-[12px] leading-4 text-secondary",
        className,
      )}
      {...props}
    />
  );
}

export type StatusTone = "neutral" | "success" | "warning" | "danger" | "accent";

const statusTones: Record<StatusTone, string> = {
  neutral: "border-border bg-surface-muted text-secondary",
  success: "border-success/20 bg-success/10 text-success",
  warning: "border-warning/20 bg-warning/10 text-warning",
  danger: "border-danger/20 bg-danger/10 text-danger",
  accent: "border-accent/20 bg-accent/10 text-accent",
};

export function StatusBadge({
  tone = "neutral",
  recording = false,
  className,
  children,
  ...props
}: React.ComponentProps<"span"> & { tone?: StatusTone; recording?: boolean }) {
  return (
    <Badge className={cn("max-w-full font-medium", statusTones[tone], className)} {...props}>
      <span
        aria-hidden
        className={cn("size-1.5 shrink-0 rounded-full", recording ? "bg-recording" : "bg-current")}
      />
      {children}
    </Badge>
  );
}
