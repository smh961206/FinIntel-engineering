import { measureDetail } from "../lib/stickyOffset";
import type { ReactNode } from "react";

export function DetailPageHeader({
  title,
  avatar,
  showAvatarOnMobile = false,
  edit,
  status,
  actions,
  children,
}: {
  title: ReactNode;
  avatar?: ReactNode;
  showAvatarOnMobile?: boolean;
  edit?: ReactNode;
  status?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header ref={measureDetail} className="detail-header @container">
      <div className="flex flex-wrap items-center gap-2 @sm:gap-4">
        {avatar && (
          <div
            className={showAvatarOnMobile ? "shrink-0 @max-sm:[&>span]:size-8" : "hidden @sm:block"}
          >
            {avatar}
          </div>
        )}
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-col gap-1 @lg:flex-row @lg:items-center @lg:gap-2">
            <div className="flex min-w-0 items-center gap-1">
              <h1
                title={typeof title === "string" ? title : undefined}
                className="truncate text-xl leading-[1.3] font-semibold @sm:text-2xl"
              >
                {title}
              </h1>
              {edit}
            </div>
            {status && (
              <div className="flex min-w-0 max-w-full shrink-0 flex-wrap items-center gap-x-2 gap-y-1">
                {status}
              </div>
            )}
          </div>
          {children && <div className="text-xs text-secondary">{children}</div>}
        </div>
        {actions && (
          <div className="ml-auto flex max-w-full shrink-0 flex-wrap items-center justify-end gap-1 @max-[32rem]:w-full @max-[32rem]:justify-end @sm:gap-2">
            {actions}
          </div>
        )}
      </div>
    </header>
  );
}
