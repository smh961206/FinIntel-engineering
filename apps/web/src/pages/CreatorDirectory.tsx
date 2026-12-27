import { EmptyState } from "../components/states";
import { SearchInput } from "../components/ui/search-input";
import { SegmentedControl } from "../components/ui/segmented-control";
import { PanelTitle } from "../components/PanelHeader";
import { measureToolbar } from "../lib/stickyOffset";
import { Pagination } from "../components/Pagination";
import { useCursorPagination, cursorPageItems } from "../lib/usePagination";
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { UserPlus, ChevronRight, Plus, UsersRound, CircleAlert } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { isProblemError } from "../api/client";
import { PageHeader } from "../components/PageHeader";
import { createCreator, listCreators, type Account, type Creator } from "../api/creators";
import { Button } from "../components/ui/button";
import { StatusBadge } from "../components/ui/badge";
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
import { accountIdentifier, platform, publicationMonitorNotice, root } from "./creatorConfig";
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
          <DialogTitle icon={UserPlus}>添加博主</DialogTitle>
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

function bindingNotice(account: Account) {
  if (account.room_binding_state === "VERIFIED" || account.room_binding_state === "RESOLVING")
    return null;
  if (account.room_error_code === "WAITING_AUTH") return "直播间核验需要授权";
  if (account.room_binding_state === "CONFLICT" || account.room_error_code === "TARGET_MISMATCH")
    return "请核对直播间归属";
  if (account.room_binding_state === "INVALID") return "请核对直播间号";
  if (account.room_error_code || account.room_binding_state === "UNKNOWN")
    return "直播间核验未完成";
  return account.live_enabled ? "直播间待绑定" : null;
}

function MonitorSetting({
  label,
  enabled,
  active,
  notice,
}: {
  label: string;
  enabled: boolean;
  active: boolean;
  notice?: string;
}) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <span className="@[740px]:sr-only">{label}</span>
      {!enabled || notice ? (
        <span className="text-balance text-muted">{enabled ? notice : "未开启"}</span>
      ) : (
        <StatusBadge tone={active ? "accent" : "neutral"}>
          {active ? "已开启" : "已配置"}
        </StatusBadge>
      )}
    </span>
  );
}

function AccountLine({ creator, account }: { creator: Creator; account: Account }) {
  const id = accountIdentifier(account);
  const displayId = id ? id.label + " · " + id.value : account.external_id;
  const issue = bindingNotice(account);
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
          aria-describedby={"account-info-" + account.id}
        >
          <PlatformBadge kind={account.platform} />
        </Link>
        <span id={"account-info-" + account.id} className="min-w-0 flex-1">
          <span className="block truncate font-mono text-xs text-secondary" title={displayId}>
            {displayId}
          </span>
          {issue && (
            <span className="mt-1 flex items-start gap-1 text-warning">
              <CircleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
              {issue}
            </span>
          )}
        </span>
      </span>
      <MonitorSetting
        label="作品监控"
        enabled={account.publication_enabled}
        notice={publicationMonitorNotice}
        active={creator.active}
      />
      <MonitorSetting
        label="直播监控"
        enabled={account.live_enabled}
        active={creator.active && account.room_binding_state === "VERIFIED"}
      />
    </div>
  );
}

function CreatorRow({ row, accounts }: { row: Creator; accounts: Account[] | undefined }) {
  return (
    <article
      aria-label={row.name}
      className={cn(
        "group relative grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-3 gap-y-2 px-4 text-sm transition-colors interactive-row @max-[740px]:pt-4",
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
            <span className="flex flex-wrap items-center gap-x-2">
              {accounts ? "未绑定" : "信息不可用"}
              {accounts && row.active && (
                <Link
                  className="relative inline-flex items-center gap-1 font-medium text-accent hover:underline"
                  to={"/creators/" + row.id + "#bind"}
                  aria-label={"为" + row.name + "绑定账号"}
                >
                  <Plus aria-hidden className="size-3.5" />
                  绑定账号
                </Link>
              )}
            </span>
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
  const status =
    filter === "已启用"
      ? "enabled"
      : filter === "已停用"
        ? "disabled"
        : filter === "未绑定"
          ? "unbound"
          : undefined;
  const list = useInfiniteQuery({
    queryKey: [...root, "list", serverQuery, status],
    refetchInterval: 30000,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      listCreators(pageParam, signal, serverQuery || undefined, 25, status),
    getNextPageParam: (page) => page.next_cursor,
  });
  const pagination = useCursorPagination("creators.page", JSON.stringify([search, filter]), list);
  const pages = (list.data?.pages ?? []).map((page) => ({
    items: page.items.map((row) => ({
      id: row.id,
      row,
      accounts: page.accounts?.filter((account) => account.creator_id === row.id),
    })),
  }));
  const rows = cursorPageItems(pages, pagination.page);
  const query = search.trim();
  const alerts = useInfiniteQuery({
    queryKey: [...root, "expired", serverQuery],
    refetchInterval: 30000,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      listCreators(pageParam, signal, serverQuery || undefined, 10, "expired"),
    getNextPageParam: (page) => page.next_cursor,
  });
  const expiredPage = useCursorPagination("creators.alerts.page", search, alerts, 10);
  const expired = cursorPageItems(alerts.data?.pages ?? [], expiredPage.page).filter(
    (row) => row.after_live_history?.[0]?.status === "expired",
  );
  return (
    <div className="@container space-y-5">
      <PageHeader description="点博主名称管理档案，点平台账号调整监控。作品监控暂时只保存设置。">
        <CreateDialog />
      </PageHeader>
      {alerts.isError && !alerts.isFetchNextPageError && (
        <ReadFailure
          name="下播提醒"
          retry={() => void alerts.refetch()}
          stale={alerts.isRefetchError}
          retrying={alerts.isFetching}
        />
      )}
      {expired.length > 0 && (
        <div
          role="alert"
          className="flex flex-wrap gap-2 rounded-md bg-danger/5 px-4 py-3 text-sm text-danger"
        >
          本场结束后的安排未执行，请查看原因
          {expired.map((row) => (
            <Link
              key={row.id}
              className="break-all font-medium underline"
              to={"/creators/" + row.id}
            >
              {row.name}
            </Link>
          ))}
          {search.trim() === serverQuery && <Pagination {...expiredPage.controls} />}
        </div>
      )}
      <section className="surface-panel relative overflow-clip" aria-label="博主列表">
        <RefreshLine active={list.isRefetching} />
        <PanelTitle
          icon={UsersRound}
          title="博主列表"
          link={{ to: "/live", label: "查看直播中心" }}
        />
        <div
          ref={measureToolbar}
          className="list-toolbar flex flex-wrap items-center justify-between gap-3"
        >
          <span className="sr-only" aria-live="polite" aria-busy={list.isPending}>
            本页 {rows.length} 项
          </span>
          <SegmentedControl
            label="筛选博主"
            options={["全部", "已启用", "已停用", "未绑定"].map((name) => [name, name] as const)}
            value={filter}
            onChange={setFilter}
          />
          <div className="relative w-full @[700px]:w-72">
            <SearchInput
              label="搜索博主"
              placeholder="搜索名称、抖音号或 UID"
              value={search}
              onChange={setSearch}
            />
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
              "column-heading hidden gap-3 border-t border-border bg-surface-muted px-4 py-2.5 text-xs font-medium text-secondary @[740px]:grid",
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
          {list.isSuccess && !rows.length ? (
            <EmptyState
              title={
                !query && filter === "全部" && !list.hasNextPage && pagination.page === 0
                  ? "还没有博主档案"
                  : "没有匹配的博主"
              }
              description={
                list.hasNextPage
                  ? "本页没有匹配结果，可以查看下一页。"
                  : !query && filter === "全部" && pagination.page === 0
                    ? "点击右上角「添加博主」，再绑定平台账号。"
                    : null
              }
              action={
                !list.hasNextPage && (query || filter !== "全部" || pagination.page !== 0) ? (
                  <Button
                    size="compact"
                    onClick={() => {
                      setSearch("");
                      setFilter("全部");
                    }}
                  >
                    清除筛选
                  </Button>
                ) : null
              }
            />
          ) : null}
          {rows.map(({ row, accounts }) => (
            <CreatorRow key={row.id} row={row} accounts={accounts} />
          ))}
        </div>
        {search.trim() === serverQuery && <Pagination sticky {...pagination.controls} />}
      </section>
    </div>
  );
}
