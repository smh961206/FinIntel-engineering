import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Power, Layers3, CircleCheck, Info } from "lucide-react";
import { useEffect, useState } from "react";
import { DetailBackLink, DetailPageHeader } from "../components/DetailPageHeader";
import { useLocation, useParams } from "react-router-dom";
import {
  creatorDetail,
  editCreator,
  selectLive,
  setPublications,
  type Account,
  type Creator,
} from "../api/creators";
import { getHealth, runtimeMode } from "../api/session";
import { queryKeys } from "../api/queryKeys";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Badge } from "../components/ui/badge";
import {
  Dialog,
  DialogClose,
  DialogTrigger,
  DialogTitle,
  DialogContent,
  DialogDescription,
} from "../components/ui/dialog";
import { cn, formatBeijingTime } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { platform, root } from "./creatorConfig";
import { Avatar, StateBadge, PlatformBadge, Failure } from "./creatorUi";
import { BindForm, RefreshRoom } from "./CreatorBinding";
import { CreatorDirectory } from "./CreatorDirectory";

const binding = {
  UNRESOLVED: "暂无标识",
  RESOLVING: "解析中",
  VERIFIED: "已绑定",
  UNKNOWN: "状态未知",
  INVALID: "标识无效",
  CONFLICT: "归属冲突",
};
const liveStatus = { LIVE: "直播中", OFFLINE: "未开播", UNKNOWN: "未知" } satisfies Record<
  Account["live_status"],
  string
>;
function SwitchTrack({ checked }: { checked: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "inline-flex h-5 w-9 shrink-0 items-center rounded-full p-0.5 transition-colors peer-focus-visible:ring-2 peer-focus-visible:ring-accent peer-focus-visible:ring-offset-2",
        checked ? "bg-accent" : "bg-muted/50",
      )}
    >
      <span
        className={cn(
          "size-4 rounded-full bg-white shadow-sm transition-transform",
          checked && "translate-x-4",
        )}
      />
    </span>
  );
}

function Profile({ id }: { id: string }) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const health = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
  });
  const mode = health.isSuccess && health.data.status === "ok" ? runtimeMode(health.data) : null;
  const connected = mode === "auth";
  const detail = useQuery({
    queryKey: [...root, "detail", id],
    queryFn: ({ signal }) => creatorDetail(id, signal),
  });
  const { hash } = useLocation();
  const selected = detail.data?.accounts.find((account) => hash === "#account-" + account.id)?.id;
  useEffect(() => {
    if (!selected) return;
    const card = document.getElementById("account-" + selected);
    card?.focus({ preventScroll: true });
    card?.scrollIntoView({ block: "nearest" });
  }, [selected]);
  const [confirming, setConfirming] = useState(false);
  const [draft, setDraft] = useState<{ base: Creator; name: string } | null>(null);
  const change = useMutation({
    mutationFn: (save: () => Promise<Creator | Account>) => save(),
    onSuccess: async () => {
      setDraft(null);
      await client.invalidateQueries({ queryKey: root });
    },
  });
  const reload = () => {
    change.reset();
    setDraft(null);
    void detail.refetch();
  };
  if (!detail.data)
    return (
      <div className="space-y-4">
        <DetailBackLink to="/creators" />
        {detail.isPending ? "正在读取档案…" : <Failure error={detail.error} reload={reload} />}
      </div>
    );
  const { creator, accounts } = detail.data;
  const name = draft?.name ?? creator.name;
  const locked = change.isPending || detail.isError;
  const disabled = locked || !!draft;
  return (
    <div className="@container space-y-6">
      <DetailPageHeader
        backTo="/creators"
        title={creator.name}
        avatar={<Avatar creator={creator} accounts={accounts} large />}
        editor={
          draft ? (
            <form
              className="flex w-full items-center gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (name.trim() && name.trim() !== draft.base.name && !locked)
                  change.mutate(() => editCreator(draft.base, csrfToken, { name: name.trim() }));
              }}
              onKeyDown={(e) => {
                if (e.key === "Escape" && !locked && !e.nativeEvent.isComposing) setDraft(null);
              }}
            >
              <Input
                autoFocus
                aria-label="博主名称"
                className="min-w-0 max-w-sm flex-1"
                value={name}
                maxLength={120}
                required
                disabled={locked}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              />
              <Button
                type="submit"
                className="ml-auto"
                variant="primary"
                disabled={!name.trim() || name.trim() === draft.base.name || locked}
              >
                {change.isPending ? "保存中…" : "保存名称"}
              </Button>
              <Button
                type="button"
                variant="ghost"
                disabled={locked}
                onClick={() => {
                  setDraft(null);
                  change.reset();
                }}
              >
                取消
              </Button>
            </form>
          ) : null
        }
        edit={
          <Button
            size="iconCompact"
            variant="ghost"
            aria-label="编辑博主名称"
            title="编辑博主名称"
            disabled={locked}
            onClick={() => setDraft({ base: creator, name: creator.name })}
          >
            <Pencil aria-hidden />
          </Button>
        }
        status={<StateBadge active={creator.active} />}
        actions={
          <Dialog open={confirming} onOpenChange={setConfirming}>
            <DialogTrigger asChild>
              <Button size="compact" disabled={disabled}>
                <Power aria-hidden />
                {creator.active ? "停用博主" : "启用博主"}
              </Button>
            </DialogTrigger>
            <DialogContent className="max-w-md">
              <DialogTitle>{creator.active ? "停用" : "启用"}博主？</DialogTitle>
              <DialogDescription className="break-all">
                「{creator.name}」
                {creator.active
                  ? "停用后会保留账号、监控设置和历史记录，可随时重新启用。"
                  : "启用后可继续绑定和管理平台账号。"}
              </DialogDescription>
              <div className="mt-5 flex justify-end gap-2">
                <DialogClose asChild>
                  <Button>取消</Button>
                </DialogClose>
                <Button
                  variant={creator.active ? "danger" : "primary"}
                  disabled={disabled}
                  onClick={() => {
                    setConfirming(false);
                    change.mutate(() =>
                      editCreator(creator, csrfToken, { active: !creator.active }),
                    );
                  }}
                >
                  {creator.active ? "确认停用" : "确认启用"}
                </Button>
              </div>
            </DialogContent>
          </Dialog>
        }
      >
        <span className="hidden @sm:inline">
          {creator.active
            ? "创建于 " + formatBeijingTime(creator.created_at).slice(0, 10)
            : "档案已停用，保留平台设置"}
          <span className="mx-2 text-muted">·</span>
        </span>
        {accounts.length} 个平台账号
      </DetailPageHeader>
      <Failure error={detail.error} reload={reload} />
      <Failure error={change.error} reload={reload} />
      <section className="space-y-4 border-t border-border pt-5">
        <h2 className="flex items-center gap-2 font-semibold">
          <Layers3 className="size-4 text-secondary" aria-hidden />
          平台账号
        </h2>
        {!accounts.length ? <p className="text-sm text-secondary">尚未绑定平台账号</p> : null}
        {accounts.length ? (
          <div className="grid items-start gap-4 @[840px]:grid-cols-2">
            {accounts.map((account) => (
              <article
                key={account.id}
                id={"account-" + account.id}
                tabIndex={-1}
                className={cn(
                  "surface-panel min-w-0 scroll-m-4 text-sm focus:outline-2 focus:outline-offset-2 focus:outline-accent",
                  accounts.length === 1 && "@[840px]:col-span-2",
                  account.live_enabled && "ring-1 ring-accent/35",
                )}
              >
                <div className="flex flex-wrap items-center justify-between gap-3 p-4 sm:px-5">
                  <div className="min-w-0 flex-1 basis-48">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="flex text-base">
                        <PlatformBadge kind={account.platform} />
                      </h3>
                      {account.live_enabled ? (
                        <Badge className="border-transparent bg-accent-soft text-accent">
                          直播平台
                        </Badge>
                      ) : null}
                    </div>
                    <p className="mt-1.5 break-all font-mono text-xs text-secondary">
                      {account.platform === "bilibili" ? "UID" : "sec_uid"} · {account.external_id}
                    </p>
                  </div>
                  {connected && creator.active ? (
                    <RefreshRoom key={account.revision} account={account} disabled={disabled} />
                  ) : null}
                </div>
                <div
                  className={cn(
                    "mx-4 grid gap-4 rounded-lg bg-surface-muted/65 p-4 sm:mx-5",
                    accounts.length === 1 && "@[580px]:grid-cols-2",
                  )}
                >
                  <div>
                    <p className="mb-1.5 text-xs text-secondary">
                      {account.platform === "douyin" ? "长期直播间" : "标准直播间"}
                    </p>
                    <div className="flex items-center gap-1.5">
                      {account.room_binding_state === "VERIFIED" ? (
                        <CircleCheck className="size-4 text-success" aria-hidden />
                      ) : null}
                      <span className="break-all font-medium tabular-nums">
                        {binding[account.room_binding_state]}{" "}
                        {account.platform === "douyin" ? account.web_rid : account.room_id}
                      </span>
                    </div>
                  </div>
                  <div>
                    <p className="mb-1.5 text-xs text-secondary">开播状态</p>
                    {account.room_checked_at ? (
                      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                        <span
                          className={cn(
                            "font-medium",
                            account.live_status === "LIVE" && "text-success",
                          )}
                        >
                          上次检查时{liveStatus[account.live_status]}
                        </span>
                        <time
                          className="text-xs tabular-nums text-muted"
                          dateTime={account.room_checked_at}
                        >
                          {formatBeijingTime(account.room_checked_at)}（北京时间）
                        </time>
                      </div>
                    ) : (
                      <span className="text-muted">暂未检查</span>
                    )}
                  </div>
                  {account.room_error_code ? (
                    <p className="col-span-full break-all text-xs text-warning">
                      最近一次检查未成功（{account.room_error_code}）
                    </p>
                  ) : null}
                </div>
                <div
                  role="group"
                  aria-label={platform[account.platform] + "监控设置"}
                  className="flex flex-wrap items-center gap-x-5 gap-y-1 px-4 py-3 sm:px-5"
                >
                  <label className="relative inline-flex min-h-9 cursor-pointer items-center gap-2 has-disabled:opacity-50">
                    <input
                      type="checkbox"
                      aria-label={platform[account.platform] + "作品监控"}
                      className="peer absolute inset-0 z-10 size-full cursor-pointer opacity-0 disabled:cursor-not-allowed"
                      checked={account.publication_enabled}
                      disabled={disabled}
                      onChange={() => change.mutate(() => setPublications(account, csrfToken))}
                    />
                    <SwitchTrack checked={account.publication_enabled} />
                    作品监控
                  </label>
                  <button
                    type="button"
                    aria-pressed={account.live_enabled}
                    aria-label={account.live_enabled ? "关闭直播监控" : "选为直播平台"}
                    title={account.live_enabled ? "关闭直播监控" : "选为直播平台"}
                    className="inline-flex min-h-9 cursor-pointer items-center gap-2 rounded-md disabled:cursor-not-allowed disabled:opacity-50"
                    disabled={disabled || (!creator.active && !account.live_enabled)}
                    onClick={() =>
                      change.mutate(() =>
                        selectLive(creator, csrfToken, account.live_enabled ? null : account.id),
                      )
                    }
                  >
                    <SwitchTrack checked={account.live_enabled} />
                    直播监控
                  </button>
                </div>
              </article>
            ))}
          </div>
        ) : null}
        {accounts.length ? (
          <p className="text-xs text-muted">
            直播监控只能选择一个平台。切换不会终止录制，当前直播未封存时无法切换。
          </p>
        ) : null}
      </section>
      {creator.active ? (
        <BindForm key={id} mode={mode} creator={creator} accounts={accounts} disabled={disabled} />
      ) : (
        <p className="text-sm text-secondary">启用博主后可添加平台账号。</p>
      )}
      <p className="flex items-start gap-2 text-xs leading-5 text-muted">
        <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
        监控设置保存在本机。当前版本尚未启动自动采集和录制。
      </p>
    </div>
  );
}

export function CreatorsPage() {
  const { id } = useParams();
  return id ? <Profile key={id} id={id} /> : <CreatorDirectory />;
}
