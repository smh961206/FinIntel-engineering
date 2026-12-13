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
