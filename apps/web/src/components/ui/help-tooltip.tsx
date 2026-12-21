import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { cn } from "../../lib/utils";

export function HelpTooltip({
  children,
  description,
  className,
  inLink = false,
}: {
  children: ReactNode;
  description: ReactNode;
  className?: string;
  inLink?: boolean;
}) {
  const id = useId();
  const anchor = useRef<HTMLSpanElement>(null);
  const tip = useRef<HTMLSpanElement>(null);
  const [mode, setMode] = useState<"preview" | "clicked" | null>(null);
  const open = mode !== null;

  useLayoutEffect(() => {
    const host = anchor.current;
    const panel = tip.current;
    if (!open || !host || !panel) return;
    const dismiss = (event: KeyboardEvent | PointerEvent) => {
      if ("key" in event ? event.key === "Escape" : !event.composedPath().includes(host)) {
        setMode(null);
      }
    };
    // 以滚动区为边界，窄屏首尾两列的说明也要完整可读。
    const position = () => {
      const area = host.closest('[role="tabpanel"]')?.getBoundingClientRect();
      const box = host.getBoundingClientRect();
      const left = (area?.left ?? 0) + 8;
      const right = (area?.right ?? window.innerWidth) - 8;
      const center = box.left + (box.width - panel.offsetWidth) / 2;
      panel.style.left = `${Math.max(left, Math.min(center, right - panel.offsetWidth)) - box.left}px`;
      const above =
        box.bottom + panel.offsetHeight > (area?.bottom ?? window.innerHeight) &&
        box.top - panel.offsetHeight >= (area?.top ?? 0);
      panel.style.top = above ? "auto" : "100%";
      panel.style.bottom = above ? "100%" : "auto";
    };
    position();
    window.addEventListener("resize", position);
    document.addEventListener("keydown", dismiss);
    document.addEventListener("pointerdown", dismiss);
    return () => {
      window.removeEventListener("resize", position);
      document.removeEventListener("keydown", dismiss);
      document.removeEventListener("pointerdown", dismiss);
    };
  }, [open, description]);

  return (
    <span
      ref={anchor}
      className={cn(
        "relative inline-flex w-fit max-w-full align-top",
        open ? "z-30" : !inLink && "z-10",
      )}
      onPointerEnter={(event) => {
        if (event.pointerType === "mouse") setMode("preview");
      }}
      onPointerLeave={(event) => {
        if (event.pointerType === "mouse") setMode(null);
      }}
    >
      {inLink ? (
        // 列表整行可打开详情，悬停只预览，不拦截点击或增加键盘停靠点。
        <span className={className}>{children}</span>
      ) : (
        <button
          type="button"
          aria-describedby={id}
          className={cn(
            "inline-flex cursor-help items-center rounded-md text-left transition-colors before:absolute before:-inset-y-1 before:inset-x-0 pointer-coarse:before:-inset-y-2",
            className,
          )}
          onFocus={() => setMode("preview")}
          onBlur={() => setMode(null)}
          onClick={() => setMode((current) => (current === "clicked" ? null : "clicked"))}
        >
          {children}
        </button>
      )}
      <span
        ref={tip}
        id={id}
        role="tooltip"
        hidden={!open}
        className="absolute w-max max-w-[min(16rem,90cqw)] py-1.5 text-left text-xs font-normal leading-5 text-pretty text-secondary"
      >
        <span className="block rounded-lg border border-border bg-surface px-3 py-2 shadow-lg">
          {description}
        </span>
      </span>
    </span>
  );
}
