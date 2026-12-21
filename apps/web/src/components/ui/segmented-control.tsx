import type { LucideIcon } from "lucide-react";
import { cn } from "../../lib/utils";

export function SegmentedControl<T extends string | boolean>({
  label,
  options,
  value,
  onChange,
  className,
}: {
  label: string;
  options: readonly (readonly [T, string, LucideIcon?])[];
  value: T;
  onChange: (value: T) => void;
  className?: string;
}) {
  return (
    <div
      role="group"
      aria-label={label}
      className={cn("flex w-fit max-w-full flex-wrap rounded-lg bg-surface-muted p-1", className)}
    >
      {options.map(([key, text, Icon]) => (
        <button
          type="button"
          key={String(key)}
          aria-pressed={value === key}
          onClick={() => onChange(key)}
          className="inline-flex min-h-7 items-center justify-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium text-secondary transition-colors aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm aria-[pressed=false]:hover:text-ink"
        >
          {Icon && <Icon aria-hidden className="size-3.5 shrink-0" />}
          {text}
        </button>
      ))}
    </div>
  );
}
