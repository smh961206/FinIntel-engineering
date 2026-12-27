import { SegmentedControl } from "./ui/segmented-control";
import { ArrowRight, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "../lib/utils";
import { measureToolbar } from "../lib/stickyOffset";
import { Link } from "react-router-dom";

export function PanelHeading({
  as: Heading = "h2",
  icon: Icon,
  title,
  children,
  className,
}: {
  as?: "h2" | "h3" | "h4" | "span";
  icon: LucideIcon;
  title?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <Heading
      title={title}
      className={cn("flex items-center gap-2 text-sm font-semibold", className)}
    >
      <Icon className="size-4 shrink-0 text-accent" aria-hidden />
      {children}
    </Heading>
  );
}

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
        "flex flex-wrap items-center justify-between gap-2 border-border px-4 py-3",
        !collapsed && "border-b",
      )}
    >
      <PanelHeading icon={Icon}>{title}</PanelHeading>
      {link ? (
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
          {summary}
          <Link
            to={link.to}
            className="inline-flex items-center gap-1 text-xs text-accent hover:underline pointer-coarse:min-h-11"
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
        <div
          ref={measureToolbar}
          className="list-toolbar flex flex-wrap items-center justify-between gap-3"
        >
          <SegmentedControl
            label={filterLabel}
            options={options}
            value={value}
            onChange={onChange}
          />
          {tools}
        </div>
      )}
    </>
  );
}
