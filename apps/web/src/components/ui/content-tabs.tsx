import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";
import { choiceNavigation } from "./choice-navigation";
import { Button } from "./button";

export function ContentTabs({ className, onKeyDown, ...props }: ComponentProps<"div">) {
  return (
    <div
      role="group"
      onKeyDown={choiceNavigation(onKeyDown)}
      className={cn("flex shrink-0 flex-wrap gap-1", className)}
      {...props}
    />
  );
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
      tabIndex={active ? 0 : -1}
      className={cn(
        "fi-content-tab h-8 gap-1.5 border-0 px-2",
        active && "text-accent hover:text-accent",
        className,
      )}
      {...props}
    />
  );
}
