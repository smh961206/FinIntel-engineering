import type { ReactNode } from "react";
import { useLocation } from "react-router-dom";

import { navigationItemForPath } from "./navigation";

export function PageHeader({
  description,
  inlineDescription = false,
  badge,
  children,
}: {
  description?: string;
  inlineDescription?: boolean;
  badge?: ReactNode;
  children?: ReactNode;
}) {
  const { pathname } = useLocation();
  const { title, icon: Icon, description: summary } = navigationItemForPath(pathname);

  return (
    <header className="page-header flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
      <div className="flex min-h-9 min-w-0 flex-wrap items-center gap-2">
        <h1 className="flex items-center gap-2 text-2xl leading-[1.3] font-semibold text-ink">
          <Icon aria-hidden="true" className="size-5 shrink-0 text-accent" />
          {title}
        </h1>
        {badge}
      </div>
      {inlineDescription && (
        <p className="min-w-0 flex-1 text-right text-sm wrap-anywhere text-secondary @max-[36rem]:order-last @max-[36rem]:flex-none @max-[36rem]:w-full @max-[36rem]:text-left">
          {description ?? summary}
        </p>
      )}
      {children ? (
        <div className="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-2">
          {children}
        </div>
      ) : null}
      {!inlineDescription && (
        <p className="min-w-0 basis-full text-sm wrap-anywhere text-secondary">
          {description ?? summary}
        </p>
      )}
    </header>
  );
}
