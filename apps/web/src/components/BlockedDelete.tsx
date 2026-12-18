import { Trash2 } from "lucide-react";
import { useId, useState } from "react";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

export function BlockedDelete({
  label,
  reason,
  variant,
  onCheck,
}: {
  label: string;
  reason: string;
  variant: "account" | "creator" | "record";
  onCheck: () => void;
}) {
  const [hint, setHint] = useState(false);
  const hintId = useId();
  return (
    <div className="relative" onMouseLeave={() => setHint(false)}>
      <Button
        type="button"
        aria-label={label}
        aria-disabled="true"
        aria-describedby={hintId}
        size={variant === "account" ? "iconCompact" : "default"}
        variant={variant === "account" ? "ghost" : "secondary"}
        className={cn(
          "cursor-help text-muted hover:border-border",
          variant === "creator"
            ? "@max-[32rem]:h-8 @max-[32rem]:gap-1 @max-[32rem]:px-2 @max-[32rem]:text-xs"
            : variant === "record" && "@max-[32rem]:size-8 @max-[32rem]:px-0",
        )}
        onMouseEnter={() => setHint(true)}
        onFocus={() => setHint(true)}
        onBlur={() => setHint(false)}
        onKeyDown={(e) => {
          if (e.key === "Escape") setHint(false);
        }}
        onClick={() => {
          setHint(true);
          onCheck();
        }}
      >
        <Trash2 aria-hidden />
        {variant !== "account" && (
          <span className={variant === "record" ? "@max-[32rem]:sr-only" : undefined}>删除</span>
        )}
      </Button>
      <div
        id={hintId}
        role="tooltip"
        hidden={!hint}
        className="absolute top-full right-0 z-20 mt-2 w-56 max-w-[80vw] rounded-lg border border-border bg-surface px-3 py-2 text-xs leading-5 text-secondary shadow-md"
      >
        {reason}
      </div>
    </div>
  );
}
