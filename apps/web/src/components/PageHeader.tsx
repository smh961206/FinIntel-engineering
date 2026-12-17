import type { ReactNode } from "react";
import { Bell } from "lucide-react";
import { useLocation } from "react-router-dom";

import { navigationItemForPath } from "./navigation";

export function PageHeader({
  description,
  badge,
  children,
}: {
  description?: string;
  badge?: ReactNode;
  children?: ReactNode;
}) {
  const { pathname } = useLocation();
  const {
    title,
    icon: Icon,
    description: summary,
  } = pathname === "/notifications"
    ? { title: "通知中心", icon: Bell, description: "查看系统通知和已读状态" }
    : navigationItemForPath(pathname);

  return (
    <header className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <div className="flex min-h-9 flex-wrap items-center gap-2">
        <h1 className="flex items-center gap-2 text-2xl leading-[1.3] font-semibold text-ink">
          <Icon aria-hidden="true" className="size-5 shrink-0 text-accent" />
          {title}
        </h1>
        {badge}
      </div>
      {children ? (
        <div className="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-2">
          {children}
        </div>
      ) : null}
      <p className="basis-full text-sm text-secondary">{description ?? summary}</p>
    </header>
  );
}
