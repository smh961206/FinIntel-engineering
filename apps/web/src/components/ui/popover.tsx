import * as PopoverPrimitive from "@radix-ui/react-popover";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export const Popover = PopoverPrimitive.Root;
export const PopoverTrigger = PopoverPrimitive.Trigger;

export function PopoverContent({
  container,
  align = "center",
  sideOffset = 6,
  collisionPadding = 8,
  className,
  ...props
}: ComponentProps<typeof PopoverPrimitive.Content> & { container?: Element | null }) {
  return (
    <PopoverPrimitive.Portal container={container ?? null}>
      <PopoverPrimitive.Content
        data-slot="popover-content"
        align={align}
        sideOffset={sideOffset}
        collisionPadding={collisionPadding}
        className={cn(
          "app-scrollbar z-50 max-h-[var(--radix-popover-content-available-height)] max-w-[var(--radix-popover-content-available-width)] overflow-y-auto overscroll-contain rounded-xl border border-border bg-surface p-4 text-ink shadow-[var(--fi-shadow)] outline-none",
          className,
        )}
        {...props}
      />
    </PopoverPrimitive.Portal>
  );
}
