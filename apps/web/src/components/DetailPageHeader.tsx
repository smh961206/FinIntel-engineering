import { ArrowLeft } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { navigationItemForPath } from "./navigation";
import { Button } from "./ui/button";

export function DetailBackLink({ to }: { to: string }) {
  return (
    <div className="flex">
      <Button asChild size="compact" variant="ghost" className="-ml-2.5 gap-1.5">
        <Link to={to}>
          <ArrowLeft aria-hidden />
          返回{navigationItemForPath(to).title}
        </Link>
      </Button>
    </div>
  );
}

export function DetailPageHeader({
  backTo,
  title,
  avatar,
  compact = false,
  edit,
  editor,
  status,
  actions,
  children,
}: {
  backTo: string;
  title: ReactNode;
  avatar?: ReactNode;
  compact?: boolean;
  edit?: ReactNode;
  editor?: ReactNode;
  status?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="@container space-y-2">
      <DetailBackLink to={backTo} />
      <div
        className={
          compact
            ? "flex items-start gap-2 @sm:items-center @sm:gap-4"
            : "flex items-center gap-2 @sm:gap-4"
        }
      >
        {avatar && (
          <div className={compact ? "shrink-0 @max-sm:[&>span]:size-10" : "hidden @sm:block"}>
            {avatar}
          </div>
        )}
        <div className="min-w-0 flex-1 space-y-1">
          {editor ? (
            editor
          ) : (
            <div
              className={
                compact
                  ? "flex flex-wrap items-center gap-x-2 gap-y-1"
                  : "flex flex-col gap-1 @lg:flex-row @lg:items-center @lg:gap-2"
              }
            >
              <div className="flex min-w-0 items-center gap-1">
                <h1
                  title={typeof title === "string" ? title : undefined}
                  className="truncate text-xl leading-[1.3] font-semibold @sm:text-2xl"
                >
                  {title}
                </h1>
                {edit}
              </div>
              {status && <div className="flex shrink-0 items-center gap-2">{status}</div>}
            </div>
          )}
          {children && <div className="text-xs text-secondary">{children}</div>}
        </div>
        {!editor && actions && (
          <div className="flex shrink-0 items-center gap-1 @sm:gap-2">{actions}</div>
        )}
      </div>
    </header>
  );
}
