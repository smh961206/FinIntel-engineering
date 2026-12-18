import { ArrowRight, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "../lib/utils";
import { Link } from "react-router-dom";

export function PanelHeader<T extends string>({
  icon: Icon,
  title,
  link,
  summary,
  tools,
  collapsed = false,
  filterLabel,
  options,
  value,
  onChange,
}: {
  icon: LucideIcon;
  title: string;
  link?: { to: string; label: string } | undefined;
  summary?: ReactNode;
  tools?: ReactNode;
  collapsed?: boolean;
  filterLabel: string;
  options: readonly (readonly [T, string])[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <>
      <div
        className={cn(
          "flex flex-wrap items-center justify-between gap-2 border-border p-4",
          !collapsed && "border-b",
        )}
      >
        <h2 className="flex items-center gap-2 font-semibold">
          <Icon className="size-4 text-accent" aria-hidden />
          {title}
        </h2>
        {link ? (
          <Link
            to={link.to}
            className="inline-flex items-center gap-1 text-xs text-accent hover:underline"
          >
            {link.label}
            <ArrowRight className="size-3.5" aria-hidden />
          </Link>
        ) : (
          summary
        )}
      </div>
      {!collapsed && (
        <div className="mx-4 mt-3 mb-1 flex flex-wrap items-center justify-between gap-2">
          <div
            role="group"
            aria-label={filterLabel}
            className="flex w-fit max-w-full flex-wrap rounded-lg bg-surface-muted p-1"
          >
            {options.map(([key, label]) => (
              <button
                type="button"
                key={key}
                aria-pressed={value === key}
                onClick={() => onChange(key)}
                className="rounded-md px-2 py-1 text-xs font-medium text-secondary hover:text-ink aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm"
              >
                {label}
              </button>
            ))}
          </div>
          {tools}
        </div>
      )}
    </>
  );
}
