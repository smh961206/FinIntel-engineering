import { skipToken, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Check, ChevronDown, Globe2, Search, UserRound, X } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { listCreators, readCreator } from "../api/creators";
import { Pagination } from "../components/Pagination";
import { ReadFailure } from "../components/ReadFailure";
import { Button } from "../components/ui/button";
import { ContentTab, ContentTabs } from "../components/ui/content-tabs";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { Input } from "../components/ui/input";
import { InlineLoading } from "../components/ui/skeleton";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { cursorPageItems, useCursorPagination } from "../lib/usePagination";
import { useTabState } from "../stores/tabState";
import { accountIdentifier, platform, root } from "./creatorConfig";

const pageSize = 10;

function CreatorPicker({ owner }: { owner: string | null }) {
  const navigate = useNavigate();
  const [search, setSearch] = useTabState("glossary.creators.search", "");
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

  return (
    <>
      <DialogHeader>
        <DialogTitle icon={UserRound}>选择博主</DialogTitle>
        <DialogDescription className="sr-only">选择博主后打开其专用词库。</DialogDescription>
        <div className="relative mt-3">
          <Search
            aria-hidden
            className="pointer-events-none absolute top-2.5 left-3 size-4 text-muted"
          />
          <Input
            autoFocus
            className="px-9"
            aria-label="搜索博主"
            placeholder="搜索名称、抖音号或 UID"
            maxLength={200}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
          {search && (
            <Button
              variant="ghost"
              size="iconCompact"
              aria-label="清空博主搜索"
              className="absolute top-0.5 right-1"
              onClick={() => setSearch("")}
            >
              <X aria-hidden />
            </Button>
          )}
        </div>
      </DialogHeader>
      <DialogBody key={JSON.stringify([query, pagination.page])} className="space-y-1 px-3 py-2">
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
            {items.map((creator) => {
              const identifiers = accounts
                .filter((account) => account.creator_id === creator.id)
                .map((account) => {
                  const id = accountIdentifier(account);
                  return `${platform[account.platform]} · ${id?.value ?? account.platform_nickname ?? account.external_id}`;
                });
              return (
                <DialogClose key={creator.id} asChild>
                  <Button
                    variant="ghost"
                    className="h-auto min-h-10 w-full justify-between py-2 text-left text-ink aria-current:bg-accent/10 aria-current:text-accent"
                    aria-current={owner === creator.id}
                    onClick={() => {
                      if (creator.id !== owner) void navigate(`/glossary/${creator.id}`);
                    }}
                  >
                    <span className="min-w-0 wrap-anywhere">
                      {creator.name}
                      {identifiers.length > 0 && (
                        <span className="mt-0.5 block text-xs font-normal text-secondary">
                          {identifiers.join(" / ")}
                        </span>
                      )}
                    </span>
                    {owner === creator.id && <Check aria-hidden className="shrink-0" />}
                  </Button>
                </DialogClose>
              );
            })}
          </>
        )}
      </DialogBody>
      {!loading && (
        <DialogFooter className="block border-t-0 p-0">
          <Pagination {...pagination.controls} />
        </DialogFooter>
      )}
    </>
  );
}

export function GlossaryScope({ owner }: { owner: string | null }) {
  const navigate = useNavigate();
  const selected = useQuery({
    queryKey: [...root, "glossary-owner", owner],
    queryFn: owner ? ({ signal }) => readCreator(owner, signal) : skipToken,
  });
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Dialog>
        <ContentTabs
          aria-label="词库范围"
          className="max-w-full flex-nowrap rounded-xl bg-surface-muted p-1"
        >
          <ContentTab
            active={!owner}
            onClick={() => {
              if (owner) void navigate("/glossary");
            }}
          >
            <Globe2 aria-hidden />
            全局词库
          </ContentTab>
          <DialogTrigger asChild>
            <ContentTab active={!!owner} className="min-w-0 shrink">
              <UserRound aria-hidden className="shrink-0" />
              <span className={owner ? "shrink-0 @max-sm:sr-only" : undefined}>博主专用</span>
              {owner && (
                <span
                  className="max-w-60 truncate @sm:border-l @sm:border-current/25 @sm:pl-2"
                  title={selected.data?.name}
                >
                  {selected.data?.name ?? `#${owner.slice(0, 8)}`}
                </span>
              )}
              <ChevronDown aria-hidden className="shrink-0" />
            </ContentTab>
          </DialogTrigger>
        </ContentTabs>
        <DialogContent variant="search" className="w-[480px]">
          <CreatorPicker owner={owner} />
        </DialogContent>
      </Dialog>
      {selected.isError && (
        <ReadFailure
          name="博主名称"
          retry={() => void selected.refetch()}
          retrying={selected.isFetching}
          stale={selected.isRefetchError}
        />
      )}
    </div>
  );
}
