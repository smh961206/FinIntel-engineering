import { SearchInput } from "../components/ui/search-input";
import { skipToken, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { BookOpenText, Check, ChevronDown, Globe2, UserRound } from "lucide-react";
import { listCreators, readCreator, type Account, type Creator } from "../api/creators";
import { readGlossary, type Glossary } from "../api/glossary";
import { Pagination } from "../components/Pagination";
import { PanelHeading } from "../components/PanelHeader";
import { ReadFailure } from "../components/ReadFailure";
import { Button } from "../components/ui/button";
import { InlineLoading } from "../components/ui/skeleton";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { cn } from "../lib/utils";
import { cursorPageItems, useCursorPagination } from "../lib/usePagination";
import { useId, useRef, useState } from "react";
import { useLayoutStore } from "../stores/layoutStore";
import { useTabIdentity, useTabState } from "../stores/tabState";
import { accountIdentifier, platform, root } from "./creatorConfig";

const pageSize = 10;

type WorkingCopy = { dirty?: boolean; saved?: { revision?: number } | null };

function glossaryHint(glossary: Glossary | undefined, copy: WorkingCopy | null) {
  if (copy?.dirty) return "未保存修改";
  if (copy?.saved?.revision) return `上次选择草稿 V${copy.saved.revision}`;
  if (!glossary) return "读取版本";
  if (glossary.state === "published") return `已发布 V${glossary.revision}`;
  return "初始词库";
}

function DirectoryItem({
  label,
  hint,
  selected,
  icon: Icon,
  detail,
  onSelect,
}: {
  label: string;
  hint: string;
  selected: boolean;
  icon: typeof Globe2;
  detail?: string;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      title={label}
      aria-pressed={selected}
      className={cn(
        "flex w-full items-center gap-2 rounded-md border p-2 text-left hover:bg-surface-muted aria-pressed:hover:bg-accent/10",
        selected ? "border-accent/40 bg-accent/5" : "border-transparent",
      )}
      onClick={onSelect}
    >
      <Icon aria-hidden className="size-4 shrink-0 text-accent" />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium text-ink">{label}</span>
        {detail && <span className="mt-0.5 block truncate text-xs text-secondary">{detail}</span>}
        <span className="mt-0.5 block text-xs text-secondary">{hint}</span>
      </span>
      {selected && <Check className="size-4 shrink-0 text-accent" />}
    </button>
  );
}

export function GlossaryScope({
  owner,
  onSelect,
}: {
  owner: string | null;
  onSelect: (owner: string | null) => void;
}) {
  const identity = useTabIdentity();
  const copies = useLayoutStore((state) =>
    identity === null ? undefined : state.viewStates[identity]?.values,
  );
  const [search, setSearch] = useTabState("glossary.creators.search", "");
  const [directoryOpen, setDirectoryOpen] = useState(false);
  const directoryId = useId();
  const toggle = useRef<HTMLButtonElement>(null);
  const directory = useRef<HTMLDivElement>(null);
  function selectOwner(id: string | null) {
    onSelect(id);
    // 宽屏保留当前行焦点。触屏切换词库后，先把焦点送回可见的目录按钮再收起。
    if (toggle.current?.getClientRects().length) {
      toggle.current.focus({ preventScroll: true });
      setDirectoryOpen(false);
    }
  }
  const query = useDebouncedValue(search.trim());
  const waiting = query !== search.trim();
  const creators = useInfiniteQuery({
    queryKey: [...root, "glossary", query],
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) => listCreators(pageParam, signal, query, pageSize),
    getNextPageParam: (page) => page.next_cursor,
    enabled: !waiting,
  });
  const pagination = useCursorPagination("glossary.creators.page", query, creators, pageSize);
  const pages = creators.data?.pages ?? [];
  const items = cursorPageItems(pages, pagination.page);
  const accounts = pages[pagination.page]?.accounts ?? [];
  const loading = waiting || creators.isPending;
  const global = useQuery({
    queryKey: ["glossary", null, "current"],
    queryFn: ({ signal }) => readGlossary(null, signal),
  });
  const selected = useQuery({
    queryKey: ["glossary", owner, "current"],
    queryFn: ({ signal }) => readGlossary(owner, signal),
    enabled: owner !== null,
  });
  const pinned = useQuery({
    queryKey: [...root, "glossary-owner", owner],
    queryFn: owner ? ({ signal }) => readCreator(owner, signal) : skipToken,
  });
  const globalCopy = readCopy(copies, null);
  const selectedVisible = !!owner && items.some((creator) => creator.id === owner);

  return (
    <aside aria-label="词库目录" className="surface-panel min-w-0 p-3 lg:sticky lg:top-4">
      <div className="flex items-center justify-between gap-2">
        <PanelHeading icon={BookOpenText} className="hidden text-sm text-ink lg:flex">
          词库目录
        </PanelHeading>
        <Button
          ref={toggle}
          className="min-h-11 lg:hidden"
          aria-controls={directoryId}
          onBlur={(event) => {
            if (!event.relatedTarget && !event.currentTarget.getClientRects().length) {
              directory.current
                ?.querySelector<HTMLButtonElement>('[aria-pressed="true"]')
                ?.focus({ preventScroll: true });
            }
          }}
          variant="ghost"
          size="compact"
          aria-expanded={directoryOpen}
          onClick={() => setDirectoryOpen(!directoryOpen)}
        >
          <BookOpenText aria-hidden className="text-accent" />
          词库目录
          <ChevronDown className={cn(directoryOpen && "rotate-180")} />
        </Button>
        <span className="text-xs text-secondary tabular-nums" aria-live="polite">
          {query
            ? `${items.length} 个博主`
            : `${(creators.data?.pages[0]?.total_count ?? 0) + 1} 个词库`}
        </span>
      </div>
      <div
        ref={directory}
        id={directoryId}
        className={cn(!directoryOpen && "hidden lg:block")}
        onFocusCapture={() => setDirectoryOpen(true)}
        onBlurCapture={(event) => {
          if (
            event.relatedTarget &&
            !event.currentTarget.contains(event.relatedTarget) &&
            !toggle.current?.getClientRects().length
          ) {
            setDirectoryOpen(false);
          }
        }}
      >
        <div className="relative mt-3">
          <SearchInput
            label="搜索词库"
            placeholder="搜索全局词库或博主"
            value={search}
            onChange={setSearch}
            maxLength={200}
            clearLabel="清空词库搜索"
          />
        </div>
        <div className="mt-3 max-h-64 space-y-0.5 overflow-y-auto overscroll-contain lg:max-h-[max(16rem,calc(100dvh-320px))]">
          <DirectoryItem
            icon={Globe2}
            label="全局词库"
            hint={glossaryHint(global.data, globalCopy)}
            selected={owner === null}
            onSelect={() => selectOwner(null)}
          />
          <p className="px-2 pt-2 text-xs font-medium text-secondary">博主专用</p>
          {owner && !selectedVisible && pinned.data && (
            <CreatorItem
              creator={pinned.data}
              accounts={[]}
              selected
              glossary={selected.data}
              copy={readCopy(copies, owner)}
              onSelect={() => selectOwner(owner)}
            />
          )}
          {loading ? (
            <InlineLoading label="正在读取博主" className="p-2" />
          ) : (
            <>
              {creators.isError && !creators.isFetchNextPageError && (
                <ReadFailure
                  name="博主列表"
                  retry={() => void creators.refetch()}
                  retrying={creators.isFetching}
                  stale={creators.isRefetchError}
                />
              )}
              {creators.isSuccess && !items.length && (
                <p role="status" className="p-4 text-center text-sm text-secondary">
                  {query ? "没有匹配的博主" : "暂无博主，请先在博主管理中添加。"}
                </p>
              )}
              {items.map((creator) => (
                <CreatorItem
                  key={creator.id}
                  creator={creator}
                  accounts={accounts}
                  selected={owner === creator.id}
                  glossary={owner === creator.id ? selected.data : undefined}
                  copy={readCopy(copies, creator.id)}
                  onSelect={() => selectOwner(creator.id)}
                />
              ))}
            </>
          )}
        </div>
        {!loading && <Pagination {...pagination.controls} />}
      </div>
    </aside>
  );
}

function readCopy(values: Record<string, string> | undefined, owner: string | null) {
  const raw = values?.[`glossary-copy:${owner ?? "global"}`];
  if (!raw || raw === "null") return null;
  try {
    return JSON.parse(raw) as WorkingCopy;
  } catch {
    return null;
  }
}

function CreatorItem({
  creator,
  accounts,
  selected,
  glossary,
  copy,
  onSelect,
}: {
  creator: Creator;
  accounts: Account[];
  selected: boolean;
  glossary: Glossary | undefined;
  copy: WorkingCopy | null;
  onSelect: () => void;
}) {
  const identifiers = accounts
    .filter((account) => account.creator_id === creator.id)
    .map((account) => {
      const id = accountIdentifier(account);
      return `${platform[account.platform]} · ${id?.value ?? account.platform_nickname ?? account.external_id}`;
    });
  return (
    <DirectoryItem
      icon={UserRound}
      label={creator.name}
      {...(identifiers.length ? { detail: identifiers.join(" / ") } : {})}
      hint={
        selected
          ? glossaryHint(glossary, copy)
          : copy?.dirty
            ? "未保存修改"
            : copy?.saved
              ? "上次查看草稿"
              : "专用词库"
      }
      selected={selected}
      onSelect={onSelect}
    />
  );
}
