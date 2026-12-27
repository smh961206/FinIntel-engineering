import { measureDetail } from "../lib/stickyOffset";
import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import { Button } from "./ui/button";
import { cn } from "../lib/utils";

function DetailTitle({ children }: { children: ReactNode }) {
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const [clipped, setClipped] = useState(false);
  const [expanded, setExpanded] = useState(false);
  useLayoutEffect(() => {
    const el = heading.current;
    if (!el || expanded) return;
    // 任务标题可能是链接。测量实际截断文字，并给展开按钮占用的宽度留出余量。
    const text = el.querySelector<HTMLElement>(".truncate") ?? el;
    const measure = () =>
      setClipped(text.scrollWidth > text.clientWidth + (toggle.current?.offsetWidth ?? 0) + 1);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(text);
    return () => observer.disconnect();
  }, [children, expanded]);
  return (
    <div className="flex min-w-0 items-center">
      <h1
        id={id}
        ref={heading}
        title={typeof children === "string" ? children : undefined}
        className={cn(
          "min-w-0 text-xl leading-[1.3] font-semibold @sm:text-2xl",
          expanded ? "wrap-anywhere [&_.truncate]:whitespace-normal" : "truncate",
        )}
      >
        {children}
      </h1>
      {clipped && (
        <Button
          ref={toggle}
          type="button"
          size="iconCompact"
          variant="ghost"
          aria-label={expanded ? "收起标题" : "展开完整标题"}
          title={expanded ? "收起标题" : "展开完整标题"}
          aria-controls={id}
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          <ChevronDown aria-hidden className={expanded ? "rotate-180" : undefined} />
        </Button>
      )}
    </div>
  );
}

export function DetailPageHeader({
  title,
  avatar,
  showAvatarOnMobile = false,
  edit,
  status,
  actions,
  children,
}: {
  title: ReactNode;
  avatar?: ReactNode;
  showAvatarOnMobile?: boolean;
  edit?: ReactNode;
  status?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header ref={measureDetail} className="detail-header @container">
      <div className="flex flex-wrap items-center gap-2 @sm:gap-4">
        {avatar && (
          <div
            className={showAvatarOnMobile ? "shrink-0 @max-sm:[&>span]:size-8" : "hidden @sm:block"}
          >
            {avatar}
          </div>
        )}
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-col gap-1 @lg:flex-row @lg:items-center @lg:gap-2">
            <div className="flex min-w-0 items-center gap-1">
              <DetailTitle>{title}</DetailTitle>
              {edit}
            </div>
            {status && (
              <div className="flex min-w-0 max-w-full shrink-0 flex-wrap items-center gap-x-2 gap-y-1">
                {status}
              </div>
            )}
          </div>
          {children && <div className="text-xs text-secondary">{children}</div>}
        </div>
        {actions && (
          <div className="ml-auto flex max-w-full shrink-0 flex-wrap items-center justify-end gap-1 @max-[32rem]:w-full @max-[32rem]:justify-end @sm:gap-2">
            {actions}
          </div>
        )}
      </div>
    </header>
  );
}
