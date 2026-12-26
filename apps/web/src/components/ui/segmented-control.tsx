import type { LucideIcon } from "lucide-react";
import { cn } from "../../lib/utils";
import { choiceNavigation } from "./choice-navigation";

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
  const hasSelection = options.some(([key]) => key === value);
  return (
    <div
      role="group"
      aria-label={label}
      onKeyDown={choiceNavigation()}
      className={cn("flex w-fit max-w-full flex-wrap rounded-lg bg-surface-muted p-1", className)}
    >
      {options.map(([key, text, Icon], index) => (
        <button
          type="button"
          key={String(key)}
          aria-pressed={value === key}
          tabIndex={value === key || (!hasSelection && index === 0) ? 0 : -1}
          onClick={() => onChange(key)}
          className="fi-segment inline-flex min-h-7 items-center justify-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium text-secondary transition-colors duration-150 active:bg-accent-soft aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm aria-[pressed=false]:hover:text-ink"
        >
          {Icon && <Icon aria-hidden className="size-3.5 shrink-0" />}
          {text}
        </button>
      ))}
    </div>
  );
}
