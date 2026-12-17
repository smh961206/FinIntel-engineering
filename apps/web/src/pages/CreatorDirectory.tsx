import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Plus, UsersRound, Search, X, Check, Radio } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { PageHeader } from "../components/PageHeader";
import { createCreator, listCreators, type Account, type Creator } from "../api/creators";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Skeleton } from "../components/ui/skeleton";
import {
  Dialog,
  DialogClose,
  DialogTrigger,
  DialogTitle,
  DialogContent,
  DialogDescription,
} from "../components/ui/dialog";
import { cn, formatBeijingTime, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { platform, root } from "./creatorConfig";
import { Avatar, StateBadge, PlatformBadge, Failure } from "./creatorUi";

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
      <DialogContent className="max-w-md">
        <DialogTitle>添加博主</DialogTitle>
        <DialogDescription>创建本地档案后，可继续绑定 B站和抖音账号。</DialogDescription>
        <form
          className="mt-5 space-y-5"
          onSubmit={(event) => {
            event.preventDefault();
            if (name.trim() && !create.isPending) create.mutate();
          }}
        >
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
          <div className="flex justify-end gap-2">
            <DialogClose asChild>
              <Button type="button" disabled={create.isPending}>
                取消
              </Button>
            </DialogClose>
            <Button variant="primary" type="submit" disabled={!name.trim() || create.isPending}>
              {create.isPending ? "正在创建…" : "创建档案"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

const columns = "@[880px]:grid-cols-[minmax(9rem,1.25fr)_minmax(0,4fr)_5rem_1rem]";
const accountColumns =
  "grid grid-cols-[minmax(0,1fr)_4.25rem_4.25rem] gap-x-2 @[880px]:grid-cols-[minmax(0,1.3fr)_1fr_1fr_10rem] @[880px]:gap-x-3";
const checkedLabel = "最近检查（北京时间）";

function AccountHeadings() {
  return (
    <div aria-hidden className={cn(accountColumns, "text-xs font-medium text-secondary")}>
      <span>绑定平台</span>
      <span>作品监控</span>
      <span>直播监控</span>
      <span className="hidden @[880px]:inline">{checkedLabel}</span>
    </div>
  );
}

function AccountLine({ creator, account }: { creator: Creator; account: Account }) {
  const live = creator.live_platform === account.platform;
  const issue = ["INVALID", "CONFLICT"].includes(account.room_binding_state)
    ? "绑定需检查"
    : account.room_error_code || account.room_binding_state === "UNKNOWN"
      ? "检查异常"
      : null;
  return (
    <Link
      to={"/creators/" + creator.id + "#account-" + account.id}
      title={"查看" + platform[account.platform] + "账号设置"}
      className={cn(
        accountColumns,
        "relative items-center gap-y-2 py-3 text-xs text-secondary transition-colors hover:bg-accent/5 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent @[880px]:py-3.5",
      )}
    >
      <span className="grid min-w-0 justify-items-start gap-1">
        <span className="text-sm text-ink">
          <PlatformBadge kind={account.platform} />
        </span>
        <span
          className="max-w-full truncate font-mono text-[11px] text-muted"
          title={account.external_id}
        >
          {account.external_id}
        </span>
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="sr-only">作品监控</span>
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
      <span className="inline-flex items-center">
        <span className="sr-only">直播监控</span>
        {live ? (
          <span
            className={cn(
              "inline-flex items-center gap-1 rounded-md px-1.5 py-1 font-medium",
              creator.active ? "bg-accent-soft text-accent" : "bg-surface-muted text-secondary",
            )}
          >
            <Radio aria-hidden className="size-3.5" />
            已选用
          </span>
        ) : (
          <span className="text-muted">{creator.live_platform ? "未选用" : "未开启"}</span>
        )}
      </span>
      <span className="col-span-full flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted tabular-nums @[880px]:col-auto">
        <span className="@[880px]:sr-only">{checkedLabel}</span>
        {account.room_checked_at ? (
          <time dateTime={account.room_checked_at}>
            {formatBeijingTime(account.room_checked_at)}
          </time>
        ) : (
          "暂未检查"
        )}
        {issue && <span className="text-warning">{issue}</span>}
      </span>
    </Link>
  );
}

function CreatorRow({ row, accounts }: { row: Creator; accounts: Account[] | undefined }) {
  return (
    <article
      aria-label={row.name}
      className={cn(
        "group relative grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-3 gap-y-3 px-4 text-sm transition-colors hover:bg-surface-muted/50 sm:px-5 @max-[880px]:pt-4",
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
      <div className="col-span-full min-w-0 @[880px]:col-auto">
        {accounts?.length ? (
          <>
            <div className="border-b border-border pb-2 @[880px]:hidden">
              <AccountHeadings />
            </div>
            <div className="divide-y divide-border/70">
              {accounts.map((account) => (
                <AccountLine key={account.id} creator={row} account={account} />
              ))}
            </div>
          </>
        ) : (
          <div className={cn(accountColumns, "py-5 text-xs text-muted")}>
            <span>{accounts ? "未绑定" : "信息不可用"}</span>
            <span aria-hidden>—</span>
            <span aria-hidden>—</span>
            <span aria-hidden className="hidden @[880px]:inline">
              —
            </span>
          </div>
        )}
      </div>
      <span className="col-start-2 row-start-1 @[880px]:col-auto @[880px]:row-auto">
        <StateBadge active={row.active} />
      </span>
      <ChevronRight
        aria-hidden
        className="col-start-3 row-start-1 size-4 text-muted group-hover:text-accent @[880px]:col-auto @[880px]:row-auto"
      />
    </article>
  );
}

export function CreatorDirectory() {
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("全部");
  const list = useInfiniteQuery({
    queryKey: [...root, "list"],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listCreators(pageParam, signal),
    getNextPageParam: (page) => page.next_cursor,
  });
  const rows =
    list.data?.pages.flatMap((page) =>
      page.items.map((row) => ({
        row,
        accounts: page.accounts?.filter((a) => a.creator_id === row.id),
      })),
    ) ?? [];
  const query = search.trim().toLowerCase();
  const matches = rows.filter(
    ({ row, accounts }) =>
      (filter === "全部" ||
        (filter === "已启用"
          ? row.active
          : filter === "已停用"
            ? !row.active
            : accounts?.length === 0)) &&
      (row.name.toLowerCase().includes(query) ||
        accounts?.some((a) => a.external_id.toLowerCase().includes(query))),
  );
  return (
    <div className="@container space-y-5">
      <PageHeader description="管理博主档案、平台账号与监控设置">
        <CreateDialog />
      </PageHeader>
      <Failure error={list.error} reload={() => void list.refetch()} />
      <section className="surface-panel overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-4 p-4 sm:px-5">
          <span className="sr-only" aria-live="polite">
            {matches.length}
            {list.hasNextPage ? "+" : ""}项
          </span>
          <div role="group" aria-label="筛选博主" className="flex rounded-lg bg-surface-muted p-1">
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
          <div className="relative w-full @[700px]:w-64">
            <Search aria-hidden className="absolute top-2.5 left-3 size-4 text-muted" />
            <Input
              className="px-9"
              aria-label="搜索博主"
              placeholder="搜索博主名称或账号 ID"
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
        {rows.length > 0 ? (
          <div
            aria-hidden
            className={cn(
              "hidden gap-3 border-t border-border bg-surface-muted/60 px-5 py-3 text-xs font-medium text-secondary @[880px]:grid",
              columns,
            )}
          >
            <span>博主名称</span>
            <AccountHeadings />
            <span>档案状态</span>
          </div>
        ) : null}
        <div className="divide-y divide-border border-t border-border">
          {list.isPending ? (
            <div role="status" className="space-y-3 p-5">
              <span className="sr-only">正在读取档案…</span>
              <Skeleton className="h-10" />
              <Skeleton className="h-10" />
            </div>
          ) : null}
          {list.isSuccess && !matches.length ? (
            <div className="grid justify-items-center gap-2 px-4 py-14 text-center text-sm text-secondary">
              <UsersRound aria-hidden className="mb-2 size-9 text-muted" />
              <p className="font-medium text-ink">
                {!rows.length ? "还没有博主档案" : "没有匹配的博主"}
              </p>
              {!rows.length ? (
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
          {matches.map(({ row, accounts }) => (
            <CreatorRow key={row.id} row={row} accounts={accounts} />
          ))}
        </div>
        {list.hasNextPage ? (
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border p-4 text-xs text-muted">
            搜索和筛选仅涵盖已加载的 {rows.length} 份档案
            <Button
              size="compact"
              disabled={list.isFetching}
              onClick={() => void list.fetchNextPage()}
            >
              {list.isFetching ? "加载中…" : "加载更多"}
            </Button>
          </div>
        ) : null}
      </section>
    </div>
  );
}
