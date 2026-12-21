import { CircleHelp, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { PanelHeading } from "../components/PanelHeader";
import { LiveHint } from "./live/LiveHint";

export function CreatorSectionHeading({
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
        <LiveHint
          className="size-7 justify-center text-muted hover:bg-surface-muted hover:text-accent focus-visible:text-accent"
          description={description}
        >
          <CircleHelp aria-hidden className="size-4" />
          <span className="sr-only">{helpLabel}</span>
        </LiveHint>
      </div>
      {children}
    </div>
  );
}
