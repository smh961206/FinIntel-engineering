import { measureToolbar } from "../lib/stickyOffset";
import { Pagination } from "../components/Pagination";
import { useCursorPagination, cursorPageItems, usePagination } from "../lib/usePagination";
import { BatchManagement } from "./CreatorOperations";
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Plus, UsersRound, Search, X, Check, Radio } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { isProblemError } from "../api/client";
import { PageHeader } from "../components/PageHeader";
import { createCreator, listCreators, type Account, type Creator } from "../api/creators";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { RefreshLine } from "../components/ui/skeleton";
import { RowSkeletons } from "../components/Loading";
import {
  Dialog,
  DialogClose,
  DialogTrigger,
  DialogTitle,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
} from "../components/ui/dialog";
import { cn, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { accountIdentifier, platform, root } from "./creatorConfig";
import { Avatar, StateBadge, PlatformBadge, Failure } from "./creatorUi";
import { ReadFailure } from "../components/ReadFailure";
import { useDebouncedValue } from "../lib/useDebouncedValue";

function CreateDialog() {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [key, setKey] = useState(newIdempotencyKey);
  const [open, setOpen] = useState(false);
  const create = useMutation({
    mutationFn: () => createCreator(name.trim(), csrfToken, key),
    onSuccess: (item) => {
      void client.invalidateQueries({ queryKey: root });
      void navigate("/creators/" + item.id);
    },
  });
  return (
    <Dialog
      open={open}
      onOpenChange={(value) => {
        if (create.isPending) return;
        if (!value && !create.isError) {
          setName("");
          setKey(newIdempotencyKey());
        }
        setOpen(value);
      }}
    >
      <DialogTrigger asChild>
        <Button variant="primary">
          <Plus aria-hidden />
          添加博主
        </Button>
      </DialogTrigger>
      <DialogContent variant="form">
        <DialogHeader>
          <DialogTitle>添加博主</DialogTitle>
        </DialogHeader>
        <form
          className="flex min-h-0 flex-1 flex-col"
          onSubmit={(event) => {
            event.preventDefault();
            if (name.trim() && !create.isPending) create.mutate();
          }}
        >
          <DialogBody>
            <DialogDescription>创建本地档案后，可继续绑定 B站和抖音账号。</DialogDescription>
            <label className="grid gap-2 text-sm font-medium">
              博主名称
              <Input
                value={name}
                required
                maxLength={120}
                placeholder="输入博主名称"
                disabled={create.isPending}
                onChange={(e) => {
                  setName(e.target.value);
                  setKey(newIdempotencyKey());
                  create.reset();
                }}
              />
            </label>
            <Failure error={create.error} />
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" disabled={create.isPending}>
                取消
              </Button>
            </DialogClose>
            <Button
              variant="primary"
              type="submit"
              loading={create.isPending}
              loadingLabel="创建中"
              disabled={!name.trim()}
            >
              创建档案
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const columns = "@[740px]:grid-cols-[minmax(9rem,1.35fr)_minmax(0,4fr)_5rem_1rem]";
const accountColumns =
  "grid grid-cols-2 gap-x-2 px-3 @[740px]:grid-cols-[minmax(0,2.2fr)_1fr_1fr] @[740px]:gap-x-3";

function AccountHeadings() {
  return (
    <div aria-hidden className={cn(accountColumns, "text-xs font-medium text-secondary")}>
      <span>绑定平台</span>
      <span>作品监控</span>
      <span>直播监控</span>
    </div>
  );
}

function AccountLine({ creator, account }: { creator: Creator; account: Account }) {
  const id = accountIdentifier(account);
  const displayId = id ? id.label + " · " + id.value : account.external_id;
  const live = account.live_enabled;
  const issue = ["INVALID", "CONFLICT"].includes(account.room_binding_state)
    ? "绑定需检查"
    : account.room_binding_state !== "VERIFIED" &&
        (account.room_error_code || account.room_binding_state === "UNKNOWN")
      ? "核验异常"
      : null;
  return (
    <div
      role="group"
      aria-label={platform[account.platform] + "账号"}
      className={cn(
        accountColumns,
        "relative items-center gap-y-2 rounded-md py-3 text-xs text-secondary transition-colors hover:bg-accent/5 focus-within:bg-accent/5 @[740px]:min-h-16",
      )}
    >
      <span className="col-span-full flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 @[740px]:col-auto">
        <Link
          className="inline-flex shrink-0 text-sm text-ink after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-accent"
          to={"/creators/" + creator.id + "#account-" + account.id}
          title={platform[account.platform]}
          aria-label={"查看" + platform[account.platform] + "账号设置"}
        >
          <PlatformBadge kind={account.platform} />
        </Link>
        <span
          className="min-w-0 flex-1 truncate font-mono text-xs text-secondary"
          title={displayId}
        >
          {displayId}
        </span>
        {issue && <span className="basis-full text-warning">{issue}</span>}
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="@[740px]:sr-only">作品监控</span>
        {account.publication_enabled ? (
          <span
            className={cn(
              "inline-flex items-center gap-1 font-medium",
              creator.active && "text-success",
            )}
          >
            <Check aria-hidden className="size-3.5" strokeWidth={2.5} />
            {creator.active ? "已开启" : "已配置"}
          </span>
        ) : (
          <span className="text-muted">未开启</span>
        )}
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="@[740px]:sr-only">直播监控</span>
        {live ? (
          <span
            className={cn(
              "inline-flex items-center gap-1 rounded-md px-1.5 py-1 font-medium",
              creator.active ? "bg-accent-soft text-accent" : "bg-surface-muted text-secondary",
            )}
          >
            <Radio aria-hidden className="size-3.5" />
            {creator.active ? "已开启" : "已配置"}
          </span>
        ) : (
          <span className="text-muted">未开启</span>
        )}
      </span>
    </div>
  );
}

function CreatorRow({ row, accounts }: { row: Creator; accounts: Account[] | undefined }) {
  return (
    <article
      aria-label={row.name}
      className={cn(
        "group relative grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-3 gap-y-2 px-4 text-sm transition-colors hover:bg-surface-muted/70 sm:px-5 @max-[740px]:pt-4",
        columns,
      )}
    >
      <Link
        to={"/creators/" + row.id}
        className="flex min-w-0 items-center gap-3 after:absolute after:inset-0 focus-visible:after:ring-2 focus-visible:after:ring-inset focus-visible:after:ring-accent"
      >
        <Avatar creator={row} accounts={accounts} />
        <span className="truncate font-semibold group-hover:text-accent" title={row.name}>
          {row.name}
        </span>
      </Link>
      <div className="col-span-full min-w-0 @[740px]:col-auto">
        {accounts?.length ? (
          <div className="divide-y divide-border/70">
            {accounts.map((account) => (
              <AccountLine key={account.id} creator={row} account={account} />
            ))}
          </div>
        ) : (
          <div className={cn(accountColumns, "py-4 text-xs text-muted")}>
            <span>{accounts ? "未绑定" : "信息不可用"}</span>
            <span className="hidden @[740px]:inline" aria-hidden>
              —
            </span>
            <span className="hidden @[740px]:inline" aria-hidden>
              —
            </span>
          </div>
        )}
      </div>
      <span className="col-start-2 row-start-1 @[740px]:col-auto @[740px]:row-auto">
        <StateBadge active={row.active} />
        {row.after_live && <span className="mt-1 block text-xs text-accent">下播后待执行</span>}
      </span>
      <ChevronRight
        aria-hidden
        className="col-start-3 row-start-1 size-4 text-muted group-hover:text-accent @[740px]:col-auto @[740px]:row-auto"
      />
    </article>
  );
}

export function CreatorDirectory({
  search,
  filter,
  setSearch,
  setFilter,
}: {
  search: string;
  filter: string;
  setSearch: (value: string) => void;
  setFilter: (value: string) => void;
}) {
  const serverQuery = useDebouncedValue(search.trim(), 220);
  const list = useInfiniteQuery({
    queryKey: [...root, "list", serverQuery],
    refetchInterval: 30000,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      listCreators(pageParam, signal, serverQuery || undefined, 25),
    getNextPageParam: (page) => page.next_cursor,
  });
  const pagination = useCursorPagination(
    "creators.page",
    JSON.stringify([search, filter]),
    list.data?.pages.length ?? 0,
    list,
  );
  const pages = (list.data?.pages ?? []).map((page) => ({
    items: page.items.map((row) => ({
      id: row.id,
      row,
      accounts: page.accounts?.filter((account) => account.creator_id === row.id),
    })),
  }));
  const rows = cursorPageItems(pages, pagination.page);
  const allRows = [
    ...new Map(
      pages.flatMap((page) => page.items.map((item) => [item.id, item] as const)),
    ).values(),
  ];
  const query = search.trim().toLowerCase();
  const matches = allRows.filter(
    ({ row, accounts }) =>
      (filter === "全部" ||
        (filter === "已启用"
          ? row.active
          : filter === "已停用"
            ? !row.active
            : accounts?.length === 0)) &&
      (row.name.toLowerCase().includes(query) ||
        row.id.toLowerCase().includes(query) ||
        accounts?.some(
          (a) =>
            a.platform_nickname?.toLowerCase().includes(query) ||
            a.external_id.toLowerCase().includes(query) ||
            a.platform_user_id?.includes(query) ||
            a.douyin_handle?.toLowerCase().includes(query) ||
            (a.platform === "bilibili" ? "B站 bilibili" : "抖音 douyin")
              .toLowerCase()
              .includes(query),
        )),
  );
  const currentIds = new Set(rows.map(({ id }) => id));
  const pageMatches = matches.filter(({ id }) => currentIds.has(id));
  const expired = allRows.filter(({ row }) => row.after_live_history?.[0]?.status === "expired");
  const expiredPage = usePagination(expired, "creators.alerts.page", search, 10);
  return (
    <div className="@container space-y-5">
      <PageHeader description="管理博主档案、平台账号与监控设置">
        <BatchManagement items={matches} />
        <CreateDialog />
      </PageHeader>
      {expired.length > 0 && (
        <div
          role="alert"
          className="flex flex-wrap gap-2 rounded-md bg-danger/5 px-4 py-3 text-sm text-danger"
        >
          下播操作未执行，请查看原因
          {expiredPage.items.map(({ row }) => (
            <Link
              key={row.id}
              className="break-all font-medium underline"
              to={"/creators/" + row.id}
            >
              {row.name}
            </Link>
          ))}
          <Pagination {...expiredPage.controls} />
        </div>
      )}
      <section className="surface-panel relative overflow-clip">
        <RefreshLine active={list.isRefetching} />
        <div
          ref={measureToolbar}
          className="list-toolbar rounded-t-[inherit] flex flex-wrap items-center justify-between gap-4 p-4 sm:px-5"
        >
          <span className="sr-only" aria-live="polite" aria-busy={list.isPending}>
            本页 {pageMatches.length} 项
          </span>
          <div
            role="group"
            aria-label="筛选博主"
            className="flex flex-wrap rounded-lg bg-surface-muted p-1"
          >
            {["全部", "已启用", "已停用", "未绑定"].map((f) => (
              <button
                type="button"
                key={f}
                aria-pressed={filter === f}
                onClick={() => setFilter(f)}
                className="rounded-md px-2.5 py-1.5 text-xs font-medium text-secondary transition-colors hover:text-ink aria-pressed:bg-surface aria-pressed:text-ink aria-pressed:shadow-sm"
              >
                {f}
              </button>
            ))}
          </div>
          <div className="relative w-full @[700px]:w-72">
            <Search aria-hidden className="absolute top-2.5 left-3 size-4 text-muted" />
            <Input
              className="px-9"
              aria-label="搜索博主"
              placeholder="搜索名称、抖音号或 UID"
              onKeyDown={(event) => {
                if (event.key === "Escape" && !event.nativeEvent.isComposing) setSearch("");
              }}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            {search ? (
              <Button
                variant="ghost"
                size="iconCompact"
                aria-label="清空搜索"
                className="absolute top-0.5 right-1"
                onClick={() => setSearch("")}
              >
                <X aria-hidden />
              </Button>
            ) : null}
          </div>
        </div>
        {list.isError && !list.isFetchNextPageError && (
          <div className="px-4 pb-4">
            <ReadFailure
              name="博主档案"
              stale={list.isRefetchError && !(isProblemError(list.error) && list.error.forbidden)}
              message={isProblemError(list.error) ? list.error.message : undefined}
              retrying={list.isFetching}
              retry={() => void list.refetch()}
            />
          </div>
        )}
        {list.isPending || rows.length > 0 ? (
          <div
            aria-hidden
            className={cn(
              "column-heading hidden gap-3 border-t border-border bg-surface-muted px-5 py-3 text-xs font-medium text-secondary @[740px]:grid",
              columns,
            )}
          >
            <span>博主名称</span>
            <AccountHeadings />
            <span>档案状态</span>
          </div>
        ) : null}
        <div className="divide-y divide-border border-t border-border">
          {list.isPending && <RowSkeletons label="正在读取博主档案" layout="creators" rows={4} />}
          {list.isSuccess && !pageMatches.length ? (
            <div className="grid justify-items-center gap-2 px-4 py-14 text-center text-sm text-secondary">
              <UsersRound aria-hidden className="mb-2 size-9 text-muted" />
              <p className="font-medium text-ink">
                {!query &&
                filter === "全部" &&
                !rows.length &&
                !list.hasNextPage &&
                pagination.page === 0
                  ? "还没有博主档案"
                  : "没有匹配的博主"}
              </p>
              {list.hasNextPage ? (
                <p>本页没有匹配结果，可以查看下一页。</p>
              ) : !query && filter === "全部" && !rows.length && pagination.page === 0 ? (
                <p>点击右上角「添加博主」，再绑定平台账号。</p>
              ) : (
                <Button
                  size="compact"
                  onClick={() => {
                    setSearch("");
                    setFilter("全部");
                  }}
                >
                  清除筛选
                </Button>
              )}
            </div>
          ) : null}
          {pageMatches.map(({ row, accounts }) => (
            <CreatorRow key={row.id} row={row} accounts={accounts} />
          ))}
        </div>
        <Pagination sticky {...pagination.controls} />
      </section>
    </div>
  );
}
