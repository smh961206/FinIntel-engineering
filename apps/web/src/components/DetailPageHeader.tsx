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
    <header className={compact ? "@container border-b border-border pb-2" : "@container space-y-2"}>
      {!compact && <DetailBackLink to={backTo} />}
      <div
        className={
          compact
            ? "flex flex-wrap items-center gap-x-1.5 gap-y-1 @sm:gap-x-3"
            : "flex items-center gap-2 @sm:gap-4"
        }
      >
        {compact && (
          <Button asChild size="iconCompact" variant="ghost" className="-ml-2">
            <Link
              to={backTo}
              aria-label={"返回" + navigationItemForPath(backTo).title}
              title={"返回" + navigationItemForPath(backTo).title}
            >
              <ArrowLeft aria-hidden />
            </Link>
          </Button>
        )}
        {avatar && (
          <div
            className={
              compact ? "shrink-0 [&>span]:size-10 @max-sm:[&>span]:size-8" : "hidden @sm:block"
            }
          >
            {avatar}
          </div>
        )}
        <div
          className={
            compact
              ? "contents @[36rem]:block @[36rem]:min-w-0 @[36rem]:flex-1"
              : "min-w-0 flex-1 space-y-1"
          }
        >
          {editor ? (
            editor
          ) : (
            <div
              className={
                compact
                  ? "flex min-w-0 flex-1 items-center gap-1 @max-[21rem]:contents"
                  : "flex flex-col gap-1 @lg:flex-row @lg:items-center @lg:gap-2"
              }
            >
              <div
                className={
                  compact
                    ? "flex min-w-0 items-center gap-1 @max-[21rem]:flex-[1_1_6.5rem]"
                    : "flex min-w-0 items-center gap-1"
                }
              >
                <h1
                  title={typeof title === "string" ? title : undefined}
                  className={
                    compact
                      ? "truncate text-base font-semibold @sm:text-xl"
                      : "truncate text-xl leading-[1.3] font-semibold @sm:text-2xl"
                  }
                >
                  {title}
                </h1>
                {!compact && edit}
              </div>
              {status && (
                <div
                  className={
                    compact
                      ? "flex shrink-0 items-center @max-[21rem]:order-1"
                      : "flex shrink-0 items-center gap-2"
                  }
                >
                  {status}
                </div>
              )}
              {compact && edit}
            </div>
          )}
          {children && (
            <div
              className={
                compact
                  ? "order-last w-full text-xs text-secondary @max-[21rem]:min-w-0 @max-[21rem]:flex-[1_0_60%]"
                  : "text-xs text-secondary"
              }
            >
              {children}
            </div>
          )}
        </div>
        {!editor && actions && (
          <div className="flex shrink-0 items-center gap-1 @sm:gap-2">{actions}</div>
        )}
      </div>
    </header>
  );
}
