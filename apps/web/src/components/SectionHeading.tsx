import { CircleHelp, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { PanelHeading } from "./PanelHeader";
import { HelpTooltip } from "./ui/help-tooltip";

export function SectionHeading({
  icon,
  title,
  helpLabel,
  description,
  children,
}: {
  icon: LucideIcon;
  title: string;
  helpLabel: string;
  description: string;
  children?: ReactNode;
}) {
  return (
    <div className="flex min-h-8 flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-1">
        <PanelHeading icon={icon} className="text-sm">
          {title}
        </PanelHeading>
        <HelpTooltip
          className="size-7 justify-center text-muted hover:bg-surface-muted hover:text-accent focus-visible:text-accent"
          description={description}
        >
          <CircleHelp aria-hidden className="size-4" />
          <span className="sr-only">{helpLabel}</span>
        </HelpTooltip>
      </div>
      {children}
    </div>
  );
}
