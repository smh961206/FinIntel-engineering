import type { UseQueryResult } from "@tanstack/react-query";
import { History } from "lucide-react";
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ComponentProps,
  type ReactNode,
  type RefObject,
} from "react";
import { isProblemError } from "../api/client";
import type { HistoryDiscard } from "../lib/useHistoryDiscard";
import { cn } from "../lib/utils";
import { Pagination } from "./Pagination";
import { ReadFailure } from "./ReadFailure";
import { useSheetReturnFocus } from "../lib/useSheetReturnFocus";
import {
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "./ui/dialog";
import { SegmentedControl } from "./ui/segmented-control";
import { InlineLoading } from "./ui/skeleton";

type Version = {
  revision: number;
  state: "seed" | "draft" | "published" | "retired" | "discarded";
};

// 提示的显示时长与接口刷新耗时无关，慢请求结束后仍能恢复焦点。
function DiscardNotice({ revision }: { revision: number }) {
  const [visible, setVisible] = useState(true);
  useEffect(() => {
    const timer = window.setTimeout(() => setVisible(false), 3000);
    return () => window.clearTimeout(timer);
  }, []);
  return visible ? `已丢弃草稿 V${revision}` : null;
}

type Props<T extends Version> = {
  description: ReactNode;
  archived: boolean;
  onArchivedChange: (archived: boolean) => void;
  archivedHint?: string;
  rows: readonly T[];
  pagination: ComponentProps<typeof Pagination>;
  query: Pick<
    UseQueryResult,
    "isPending" | "isError" | "isRefetchError" | "isRefetching" | "error"
  > & {
    isFetchNextPageError?: boolean;
    refetch: () => Promise<unknown>;
  };
  busy?: boolean;
  discarded: HistoryDiscard | null;
  beforeList?: ReactNode;
  afterList?: ReactNode;
  children: (version: T) => ReactNode;
};

type HistoryTrigger = { triggerRef: RefObject<HTMLButtonElement | null> };

export function VersionHistoryDialog({
  triggerRef,
  children,
}: HistoryTrigger & { children: ReactNode }) {
  const returnFocus = useSheetReturnFocus(triggerRef);
  return (
    <DialogContent motion="right-sheet" {...returnFocus}>
      {children}
    </DialogContent>
  );
}

export function VersionHistorySheet<T extends Version>({
  triggerRef,
  ...props
}: Props<T> & HistoryTrigger) {
  return (
    <VersionHistoryDialog triggerRef={triggerRef}>
      <VersionHistoryContent {...props} />
    </VersionHistoryDialog>
  );
}

export function VersionHistoryContent<T extends Version>({
  description,
  archived,
  onArchivedChange,
  archivedHint = "仅供查看，不能发布或继续编辑。",
  rows,
  pagination,
  query,
  busy,
  discarded,
  beforeList,
  afterList,
  children,
}: Props<T>) {
  const list = useRef<HTMLOListElement>(null);
  const empty = useRef<HTMLParagraphElement>(null);
  const handled = useRef<HistoryDiscard | null>(null);
  const { isPending: pending, error } = query;
  const restricted = isProblemError(error) && (error.forbidden || error.unauthenticated);
  // 续页失败由分页栏提供重试。权限失效时连同缓存的版本、说明和总数一起隐藏。
  const failed =
    restricted || (query.isError && !query.isRefetchError && !query.isFetchNextPageError);
  const stale = !failed && query.isRefetchError && !query.isFetchNextPageError;
  useLayoutEffect(() => {
    if (!discarded || handled.current === discarded) return;
    if (archived) {
      handled.current = discarded;
      return;
    }
    if (busy || pending || failed || rows.some((row) => row.revision === discarded.revision))
      return;
    // 刷新结束后原触发按钮已消失。聚焦相邻版本，避免把列表滚回顶部。
    handled.current = discarded;
    const item = list.current?.children[Math.min(discarded.index, rows.length - 1)];
    const target = item?.querySelector<HTMLButtonElement>("button[aria-pressed]") ?? empty.current;
    target?.focus({ preventScroll: true });
  }, [archived, busy, discarded, failed, pending, rows]);

  return (
    <>
      <DialogHeader>
        <div className="flex flex-wrap items-center justify-between gap-1">
          <DialogTitle icon={History}>版本历史</DialogTitle>
          <span role="status" className="text-xs text-success">
            {discarded && <DiscardNotice key={discarded.revision} revision={discarded.revision} />}
          </span>
        </div>
        <DialogDescription>{description}</DialogDescription>
      </DialogHeader>
      <DialogBody className="[overflow-anchor:none]">
        <SegmentedControl
          label="历史范围"
          value={archived}
          onChange={onArchivedChange}
          options={[
            [false, "可用版本"],
            [true, "已丢弃"],
          ]}
        />
        {!failed &&
          (archived ? <p className="text-xs text-secondary">{archivedHint}</p> : beforeList)}
        {(failed || stale) && (
          <ReadFailure
            name="版本历史"
            stale={stale}
            message={restricted ? error.message : undefined}
            retrying={query.isRefetching}
            retry={() => void query.refetch()}
          />
        )}
        {pending ? (
          <InlineLoading label="读取版本历史" />
        ) : failed ? null : !rows.length ? (
          <p ref={empty} tabIndex={-1} className="py-6 text-center text-sm text-secondary">
            {archived ? "暂无已丢弃草稿" : "暂无保存版本。"}
          </p>
        ) : (
          <ol
            ref={list}
            aria-label={archived ? "已丢弃草稿" : "版本历史"}
            key={`${archived}-${pagination.page}`}
          >
            {rows.map((row) => (
              <li
                key={row.revision}
                className="relative pl-5 pb-1 last:pb-0 before:absolute before:inset-y-0 before:left-2 before:w-px before:bg-border first:before:top-5 last:before:bottom-auto last:before:h-5 only:before:hidden"
              >
                <span
                  aria-hidden
                  className={cn(
                    "absolute left-1 top-4 size-2 rounded-full ring-2 ring-surface",
                    row.state === "published"
                      ? "bg-success"
                      : row.state === "draft"
                        ? "bg-warning"
                        : "bg-muted",
                  )}
                />
                {children(row)}
              </li>
            ))}
          </ol>
        )}
        {!failed && afterList}
      </DialogBody>
      {!failed && <Pagination {...pagination} />}
    </>
  );
}
