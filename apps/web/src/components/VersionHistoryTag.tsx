import { ChevronDown } from "lucide-react";
import type { RefObject } from "react";
import { StatusBadge, type StatusTone } from "./ui/badge";
import { cn } from "../lib/utils";

export function VersionHistoryTag({
  ref,
  tone,
  label,
  expanded,
  onClick,
}: {
  ref: RefObject<HTMLButtonElement | null>;
  tone: StatusTone;
  label: string;
  expanded?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      ref={ref}
      type="button"
      className="flex min-h-8 items-center gap-1 rounded-md px-1 text-secondary hover:bg-surface-muted"
      aria-label={`打开版本历史，当前为${label}`}
      title="版本历史"
      aria-haspopup="dialog"
      aria-expanded={expanded}
      onClick={onClick}
    >
      <StatusBadge tone={tone}>{label}</StatusBadge>
      <ChevronDown aria-hidden className={cn("size-3.5", expanded && "rotate-180")} />
    </button>
  );
}
