import { AlertCircle, CheckCircle2, ChevronRight, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "../../lib/utils";

export function SectionTitle({
  title,
  sub,
  children,
}: {
  title: string;
  sub?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
      <div className="min-w-0">
        <h2 className="text-xl font-semibold tracking-tight text-ink">{title}</h2>
        {sub && <p className="mt-1 text-xs leading-5 text-secondary">{sub}</p>}
      </div>
      {children}
    </header>
  );
}
export function SettingGroup({
  title,
  action,
  children,
}: {
  title?: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="min-w-0">
      {title && (
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-[15px] font-semibold">{title}</h3>
          {action}
        </div>
      )}
      <div className="surface-panel divide-y divide-border text-sm">{children}</div>
    </section>
  );
}
export function SettingRow({
  title,
  description,
  value,
  action,
  icon: Icon,
  leading,
}: {
  title: ReactNode;
  description?: ReactNode;
  value?: ReactNode;
  action?: ReactNode;
  icon?: LucideIcon;
  leading?: ReactNode;
}) {
  return (
    <div className="flex min-h-14 min-w-0 items-center gap-3 px-3 py-3.5 @md:px-4">
      {Icon && (
        <span className="hidden size-8 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent @sm:flex">
          <Icon className="size-[18px]" aria-hidden />
        </span>
      )}
      {leading}
      <div className="flex min-w-0 flex-1 flex-col gap-1 @md:flex-row @md:items-center @md:justify-between @md:gap-3">
        <div className="min-w-0">
          <div className="font-medium wrap-anywhere text-ink">{title}</div>
          {description && (
            <div className="mt-0.5 text-xs leading-5 wrap-anywhere text-secondary">
              {description}
            </div>
          )}
        </div>
        {value != null && (
          <div className="min-w-0 text-sm font-medium wrap-anywhere tabular-nums @md:text-right">
            {value}
          </div>
        )}
      </div>
      {action}
    </div>
  );
}
export function StateText({
  tone = "neutral",
  children,
}: {
  tone?: "success" | "warning" | "danger" | "neutral";
  children: ReactNode;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 text-xs font-medium",
        {
          success: "text-success",
          warning: "text-warning",
          danger: "text-danger",
          neutral: "text-secondary",
        }[tone],
      )}
    >
      <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-current" />
      {children}
    </span>
  );
}
export function Disclosure({
  title,
  aside,
  children,
  open,
  onToggle,
}: {
  title: string;
  aside?: ReactNode;
  children: ReactNode;
  open?: boolean;
  onToggle?: (open: boolean) => void;
}) {
  return (
    <details
      className="group/disclose min-w-0 border-t border-border text-sm"
      open={open}
      onToggle={onToggle ? (e) => onToggle(e.currentTarget.open) : undefined}
    >
      <summary className="flex min-h-12 cursor-pointer list-none items-center gap-2 py-2 text-[13px] font-medium text-secondary hover:text-accent [&::-webkit-details-marker]:hidden">
        <ChevronRight aria-hidden className="size-4 shrink-0 group-open/disclose:rotate-90" />
        {title}
        {aside != null && (
          <span className="ml-auto text-right text-xs font-normal text-secondary">{aside}</span>
        )}
      </summary>
      <div className="min-w-0 pb-4">{children}</div>
    </details>
  );
}
export function StatusMessage({
  title,
  description,
  action,
  ok = false,
}: {
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  ok?: boolean;
}) {
  const Icon = ok ? CheckCircle2 : AlertCircle;
  return (
    <div
      className={cn(
        "flex items-start gap-3 rounded-panel border p-4 text-sm",
        ok ? "border-success/20 bg-success/5" : "border-warning/25 bg-warning/5",
      )}
    >
      <Icon
        className={cn("mt-0.5 size-[18px] shrink-0", ok ? "text-success" : "text-warning")}
        aria-hidden
      />
      <div className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 flex-1 basis-52 wrap-anywhere">
          <h3 className="font-semibold">{title}</h3>
          {description && (
            <div className="mt-1 text-[13px] leading-5 text-secondary">{description}</div>
          )}
        </div>
        {action}
      </div>
    </div>
  );
}
