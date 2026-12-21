import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export function Textarea({ className, ...props }: ComponentProps<"textarea">) {
  return (
    <textarea
      {...props}
      className={cn(
        "block w-full min-w-0 resize-y rounded-md border border-border bg-surface px-3 py-2 text-sm leading-6 text-ink transition-colors placeholder:text-muted focus:border-accent/60 focus:ring-2 focus:ring-accent/15 focus:outline-none disabled:cursor-not-allowed disabled:opacity-50",
        className,
      )}
    />
  );
}
