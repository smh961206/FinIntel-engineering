import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type * as React from "react";

import { cn } from "../../lib/utils";

export const Dialog = DialogPrimitive.Root;
export const DialogTrigger = DialogPrimitive.Trigger;
export const DialogClose = DialogPrimitive.Close;

export function DialogContent({
  className,
  children,
  motion = "center",
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content> & {
  motion?: "center" | "right-sheet";
}) {
  const isRightSheet = motion === "right-sheet";
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="fi-dialog-overlay fixed inset-0 z-50 bg-[var(--fi-overlay)] backdrop-blur-[1px]" />
      <DialogPrimitive.Content
        className={cn(
          isRightSheet
            ? "fi-sheet-right fixed inset-y-0 right-0 z-50 flex h-full w-[min(440px,calc(100vw-16px))] flex-col border-l border-border bg-surface text-ink shadow-[var(--fi-shadow)] sm:rounded-l-[12px]"
            : "fi-dialog-center fixed top-[12vh] left-1/2 z-50 w-[min(620px,calc(100vw-24px))] -translate-x-1/2 rounded-[12px] border border-border bg-surface p-5 text-ink shadow-[var(--fi-shadow)]",
          className,
        )}
        {...props}
      >
        {children}
        <DialogPrimitive.Close
          aria-label="关闭"
          className="absolute top-3 right-3 inline-flex size-8 items-center justify-center rounded-[6px] text-muted transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface-muted hover:text-ink active:scale-90"
        >
          <X className="size-4" />
        </DialogPrimitive.Close>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}

export function DialogSheetContent({
  className,
  children,
  closeLabel = "关闭侧边面板",
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content> & {
  closeLabel?: string;
}) {
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="fi-dialog-overlay fixed inset-0 z-50 bg-[var(--fi-overlay)] backdrop-blur-[1px]" />
      <DialogPrimitive.Content
        className={cn(
          "fi-sheet-left fixed inset-y-0 left-0 z-50 flex w-[min(84vw,300px)] flex-col border-r border-border bg-sidebar text-ink shadow-[var(--fi-shadow)]",
          className,
        )}
        {...props}
      >
        {children}
        <DialogPrimitive.Close
          aria-label={closeLabel}
          className="absolute top-3 right-3 inline-flex size-8 items-center justify-center rounded-[6px] text-muted transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface-muted hover:text-ink active:scale-90"
        >
          <X className="size-4" />
        </DialogPrimitive.Close>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}

export function DialogTitle({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Title>) {
  return (
    <DialogPrimitive.Title
      className={cn("text-lg leading-[1.3] font-semibold text-ink", className)}
      {...props}
    />
  );
}

export function DialogDescription({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Description>) {
  return (
    <DialogPrimitive.Description
      className={cn("mt-1 text-sm text-secondary", className)}
      {...props}
    />
  );
}
