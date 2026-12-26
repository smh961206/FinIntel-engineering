import * as React from "react";
import { ChevronDown } from "lucide-react";

import { cn } from "../../lib/utils";

export function Select({ className, children, ...props }: React.ComponentProps<"select">) {
  // 外层负责宽度和箭头定位，容器断点切换时两者须同步。
  const classes = className?.split(/\s+/) ?? [];
  const isWidth = (token: string) => /^(?:\S+:)?w-/.test(token);
  const widths = classes.filter(isWidth);
  return (
    <span className={cn("relative inline-flex", widths.length > 0 && "min-w-0", widths)}>
      <select
        className={cn(
          "h-9 min-w-36 appearance-none rounded-control border border-border bg-surface py-0 pr-9 pl-3 text-sm text-ink transition-[border-color,background-color,box-shadow] duration-150 ease-out focus:border-accent/60 focus:ring-2 focus:ring-accent/15 focus:outline-none disabled:opacity-50",
          widths.length > 0 && "w-full min-w-0",
          classes.filter((token) => !isWidth(token)),
        )}
        {...props}
      >
        {children}
      </select>
      <ChevronDown
        aria-hidden="true"
        className="pointer-events-none absolute top-1/2 right-3 size-4 -translate-y-1/2 text-muted"
      />
    </span>
  );
}
