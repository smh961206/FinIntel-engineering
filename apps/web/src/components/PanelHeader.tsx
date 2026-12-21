import { ArrowRight, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "../lib/utils";
import { Link } from "react-router-dom";

export function PanelTitle({
  icon: Icon,
  title,
  link,
  summary,
  collapsed = false,
}: {
  icon: LucideIcon;
  title: string;
  link?: { to: string; label: string } | undefined;
  summary?: ReactNode;
  collapsed?: boolean;
}) {
  return (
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
        <div className="flex items-center gap-3">
          {summary}
          <Link
            to={link.to}
            className="inline-flex items-center gap-1 text-xs text-accent hover:underline"
          >
            {link.label}
            <ArrowRight className="size-3.5" aria-hidden />
          </Link>
        </div>
      ) : (
        summary
      )}
    </div>
  );
}

export function PanelHeader<T extends string>({
  tools,
  filterLabel,
  options,
  value,
  onChange,
  ...title
}: React.ComponentProps<typeof PanelTitle> & {
  tools?: ReactNode;
  filterLabel: string;
  options: readonly (readonly [T, string])[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <>
      <PanelTitle {...title} />
      {!title.collapsed && (
        <div className="list-toolbar flex flex-wrap items-center justify-between gap-3 px-4 pt-3 pb-1">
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
                className="rounded-md px-2.5 py-1.5 text-xs font-medium text-secondary transition-colors hover:text-ink aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm"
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
