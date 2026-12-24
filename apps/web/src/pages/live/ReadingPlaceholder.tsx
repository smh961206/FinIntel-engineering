import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "../../lib/utils";

export function PlaceholderArt({
  icon: Icon,
  animated = false,
}: {
  icon: LucideIcon;
  animated?: boolean;
}) {
  return (
    <div
      aria-hidden
      data-reading-placeholder
      className="relative my-5 grid h-14 w-24 place-items-center text-accent"
    >
      <span className="absolute inset-x-5 inset-y-1 -rotate-12 rounded-xl bg-accent/10" />
      <span className="relative grid size-11 place-items-center rounded-lg bg-accent-soft">
        <Icon className="size-6" strokeWidth={1.6} />
      </span>
      <span
        className={cn(
          "absolute top-1 right-1 size-1.5 rounded-full bg-accent/30",
          animated && "motion-safe:animate-pulse",
        )}
      />
      <span
        className={cn(
          "absolute bottom-2 left-1 size-1 rounded-full bg-accent/40",
          animated && "motion-safe:animate-pulse [animation-delay:300ms]",
        )}
      />
    </div>
  );
}

export function ReadingPlaceholder({
  icon,
  title,
  description,
  children,
}: {
  icon: LucideIcon;
  title: string;
  description?: string;
  children?: ReactNode;
}) {
  return (
    <div className="flex min-h-full flex-col items-center justify-center gap-3 px-3 py-4 text-center">
      <PlaceholderArt icon={icon} />
      <div>
        <h3 className="text-sm font-semibold text-ink">{title}</h3>
        {description && (
          <p className="mt-1.5 max-w-64 text-xs leading-5 text-muted">{description}</p>
        )}
      </div>
      {children}
    </div>
  );
}
