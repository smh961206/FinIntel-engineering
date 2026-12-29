import { isComposingKey } from "../../lib/isComposingKey";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { X, type LucideIcon } from "lucide-react";
import type * as React from "react";

import { cn } from "../../lib/utils";

export const Dialog = DialogPrimitive.Root;
export const DialogTrigger = DialogPrimitive.Trigger;
export const DialogClose = DialogPrimitive.Close;

const dialogSizes = {
  confirm: "w-[400px] [--limit:min(400px,80dvh)]",
  form: "w-[480px] [--limit:min(640px,85dvh)]",
  regular: "w-[620px] [--limit:min(640px,85dvh)]",
  search: "w-[620px] [--limit:min(640px,85dvh)]",
  verification: "w-[480px] [--limit:min(800px,90dvh)]",
  large: "w-[840px] [--limit:min(800px,90dvh)]",
  detail: "w-[1000px] [--limit:90dvh]",
};

export function DialogContent({
  className,
  children,
  onEscapeKeyDown,
  motion = "center",
  variant = "regular",
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content> & {
  motion?: "center" | "right-sheet";
  variant?: keyof typeof dialogSizes;
}) {
  const isRightSheet = motion === "right-sheet";
  return (
    <DialogPrimitive.Portal>
      <DialogPrimitive.Overlay className="fi-dialog-overlay fixed inset-0 z-50 bg-[var(--fi-overlay)] backdrop-blur-[1px]" />
      <DialogPrimitive.Content
        onEscapeKeyDown={(event) => {
          const target = event.target;
          if (
            isComposingKey(event) ||
            (target instanceof HTMLInputElement &&
              target.hasAttribute("data-search-field") &&
              target.value)
          ) {
            event.preventDefault();
            return;
          }
          onEscapeKeyDown?.(event);
        }}
        data-variant={isRightSheet ? undefined : variant}
        className={cn(
          isRightSheet
            ? "fi-sheet-right fixed inset-y-0 right-0 z-50 flex h-dvh w-[440px] max-w-[calc(100vw-16px)] flex-col overflow-hidden border-l border-border bg-surface text-ink shadow-[var(--fi-shadow)] sm:rounded-l-[12px]"
            : "fi-dialog-center fixed left-1/2 z-50 flex max-w-[calc(100vw-24px)] flex-col overflow-hidden rounded-[12px] border border-border bg-surface text-ink shadow-[var(--fi-shadow)]",
          !isRightSheet && dialogSizes[variant],
          className,
        )}
        {...props}
      >
        {children}
        <DialogPrimitive.Close
          aria-label="关闭"
          className="absolute top-3 right-3 z-10 inline-flex size-8 items-center justify-center rounded-[6px] text-muted transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface-muted hover:text-ink active:scale-90"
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
          "fi-sheet-left fixed inset-y-0 left-0 z-50 flex h-dvh w-[min(84vw,300px)] flex-col overflow-hidden border-r border-border bg-sidebar text-ink shadow-[var(--fi-shadow)]",
          className,
        )}
        {...props}
      >
        {children}
        <DialogPrimitive.Close
          aria-label={closeLabel}
          className="absolute top-3 right-3 z-10 inline-flex size-8 items-center justify-center rounded-[6px] text-muted transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface-muted hover:text-ink active:scale-90"
        >
          <X className="size-4" />
        </DialogPrimitive.Close>
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
}

export function DialogTitle({
  icon: Icon,
  children,
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Title> & { icon: LucideIcon }) {
  return (
    <DialogPrimitive.Title
      className={cn(
        "flex min-w-0 items-center gap-2 text-lg leading-[1.3] font-semibold wrap-anywhere text-ink",
        className,
      )}
      {...props}
    >
      <Icon aria-hidden className="size-4 shrink-0 text-accent" />
      {children}
    </DialogPrimitive.Title>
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

/** 标题与操作区固定，只有正文参与滚动。 */
export function DialogHeader({ className, ...props }: React.ComponentProps<"header">) {
  return (
    <header
      data-dialog-section="header"
      className={cn("shrink-0 border-b border-border px-5 py-4 pr-12", className)}
      {...props}
    />
  );
}

// 正文可能嵌在表单内，直接测量滚动容器，保留原有表单和分页结构。
function observeDialogBody(body: HTMLDivElement | null) {
  const dialog = body?.closest<HTMLElement>(".fi-dialog-center");
  if (!body || !dialog || typeof ResizeObserver === "undefined") return;

  const measure = () =>
    dialog.toggleAttribute("data-overflow", body.scrollHeight > body.clientHeight);
  const observer = new ResizeObserver(measure);
  const observeContent = () => {
    observer.disconnect();
    observer.observe(body);
    for (const child of body.children) observer.observe(child);
    measure();
  };
  observeContent();
  const changes = new MutationObserver(observeContent);
  changes.observe(body, { childList: true });

  const viewport = window.visualViewport;
  const updateViewport = () => {
    if (!viewport || viewport.scale !== 1) return;
    dialog.style.setProperty("--visible-height", `${viewport.height}px`);
    dialog.style.setProperty("--visible-top", `${viewport.offsetTop}px`);
    const active = document.activeElement;
    if (active && body.contains(active)) active.scrollIntoView({ block: "nearest" });
  };
  const revealInvalid = () => {
    const invalid = body.querySelector<HTMLElement>(
      ':invalid:not(form):not(fieldset), [aria-invalid="true"]',
    );
    invalid?.scrollIntoView({ block: "nearest" });
  };
  dialog.addEventListener("invalid", revealInvalid, true);
  dialog.addEventListener("submit", revealInvalid, true);
  updateViewport();
  viewport?.addEventListener("resize", updateViewport);
  viewport?.addEventListener("scroll", updateViewport);
  return () => {
    observer.disconnect();
    changes.disconnect();
    dialog.removeEventListener("invalid", revealInvalid, true);
    dialog.removeEventListener("submit", revealInvalid, true);
    viewport?.removeEventListener("resize", updateViewport);
    viewport?.removeEventListener("scroll", updateViewport);
  };
}

export function DialogBody({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      ref={observeDialogBody}
      data-dialog-section="body"
      className={cn(
        "app-scrollbar min-h-0 min-w-0 flex-1 space-y-3 overflow-y-auto overscroll-contain px-5 py-4",
        className,
      )}
      {...props}
    />
  );
}

export function DialogFooter({ className, ...props }: React.ComponentProps<"footer">) {
  return (
    <footer
      data-dialog-section="footer"
      className={cn(
        "flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-border bg-surface px-5 py-3",
        className,
      )}
      {...props}
    />
  );
}
