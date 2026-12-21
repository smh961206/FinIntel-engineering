import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";
import { Button } from "./button";

export function ContentTabs({ className, ...props }: ComponentProps<"div">) {
  return <div role="group" className={cn("flex shrink-0 flex-wrap gap-1", className)} {...props} />;
}

export function ContentTab({
  active,
  className,
  ...props
}: ComponentProps<"button"> & { active: boolean }) {
  return (
    <Button
      type="button"
      variant="ghost"
      aria-pressed={active}
      className={cn(
        "h-8 gap-1.5 rounded-lg px-2",
        active && "bg-accent/10 text-accent hover:bg-accent/10 hover:text-accent",
        className,
      )}
      {...props}
    />
  );
}
