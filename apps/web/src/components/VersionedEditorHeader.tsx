import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { PanelHeading } from "./PanelHeader";

export function VersionedEditorHeader({
  icon,
  title,
  headingTitle,
  badges,
  description,
  status,
  actions,
}: {
  icon: LucideIcon;
  title: ReactNode;
  headingTitle?: string;
  badges?: ReactNode;
  description?: ReactNode;
  status?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-3 @md:flex-row @md:items-start @md:justify-between">
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <PanelHeading icon={icon} {...(headingTitle ? { title: headingTitle } : {})}>
            {title}
          </PanelHeading>
          {badges}
        </div>
        {description ? <div className="text-xs text-secondary">{description}</div> : null}
        {status}
      </div>
      {actions ? (
        <div className="editor-actions flex max-w-full flex-wrap items-center justify-end gap-1 @md:shrink-0 @md:pt-0.5">
          {actions}
        </div>
      ) : null}
    </div>
  );
}
