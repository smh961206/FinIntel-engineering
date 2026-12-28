import { Spinner } from "../components/ui/skeleton";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CircleAlert,
  CircleCheck,
  CircleMinus,
  Link2,
  Plus,
  Pencil,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { useId, useState } from "react";
import { listCredentials } from "../api/credentials";
import {
  bindAccount,
  refreshBinding,
  saveManualRoom,
  type Account,
  type Creator,
} from "../api/creators";
import { queryKeys } from "../api/queryKeys";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTrigger,
  DialogClose,
} from "../components/ui/dialog";
import { Input } from "../components/ui/input";
import { Select } from "../components/ui/select";
import { usePlatformAuthPanel } from "../components/platformAuthContext";
import { cn, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { CopyValue } from "../components/CopyValue";
import { validProfileUrl, platform, root, roomBase, roomNumberFor } from "./creatorConfig";
import { Failure, PlatformBadge } from "./creatorUi";

export function AccountAuthorization({ account }: { account: Account }) {
  const { setPanel } = usePlatformAuthPanel();
  // 只订阅底栏读回的授权状态，账号卡片不单独轮询或触发平台复核。
  const credentials = useQuery({
    queryKey: [...queryKeys.credentials, "platform"],
    queryFn: ({ signal }) => listCredentials(signal),
    enabled: false,
  });
  const needsCheck =
    account.room_binding_state !== "VERIFIED" && account.room_error_code === "WAITING_AUTH";
  const credential =
    credentials.isSuccess && !credentials.isPaused
      ? credentials.data.items.find((item) => item.platform === account.platform)
      : undefined;
  if (
    !needsCheck &&
    (credentials.isPending || (credential?.state === "valid" && credential.reusable))
  )
    return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-1 text-xs text-warning">
      {!needsCheck && (
        <span>
          {credential?.state === "expired"
            ? "平台授权已过期"
            : credential?.state === "missing" || credential?.state === "revoked"
              ? "尚未授权"
              : "平台授权待确认"}
        </span>
      )}
      <Button
        type="button"
        size="compact"
        variant="ghost"
        className="px-1 text-accent"
        aria-haspopup="dialog"
        onClick={() => setPanel(account.platform)}
      >
        <ShieldCheck aria-hidden />
        查看{platform[account.platform]}授权
      </Button>
    </div>
  );
}

export function BindForm({
  mode,
  creator,
  accounts,
  disabled,
}: {
  mode: string | null | undefined;
  creator: Creator;
  accounts: Account[];
  disabled: boolean;
}) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [url, setUrl] = useState("");
  const [selected, setSelected] = useState<Account["platform"]>("bilibili");
  const [key, setKey] = useState(newIdempotencyKey);
  const available = (["bilibili", "douyin"] as const).filter(
    (p) => !accounts.some((row) => row.platform === p),
  );
  const target = available.includes(selected) ? selected : available[0];
  const { setPanel } = usePlatformAuthPanel();
  const [expanded, setExpanded] = useState(false);
  const credentials = useQuery({
    queryKey: [...queryKeys.credentials, "platform"],
    queryFn: ({ signal }) => listCredentials(signal),
    enabled: mode === "auth" && !!target,
    staleTime: 15_000,
  });
  const credential = credentials.data?.items.find((item) => item.platform === target);
  const ready =
    mode === "auth" &&
    credentials.isSuccess &&
    credential?.state === "valid" &&
    credential.reusable;
  const bind = useMutation({
    mutationFn: async () => {
      if (!target || !ready) throw new Error("平台核验不可用");
      return bindAccount(creator.id, csrfToken, key, {
        platform: target,
        profile_url: url.trim(),
        live_enabled: false,
        publication_enabled: false,
      });
    },
    onSuccess: () => {
      setUrl("");
      setKey(newIdempotencyKey());
    },
    onSettled: () => client.invalidateQueries({ queryKey: root }),
  });
  if (!target) return null;
  const single = available.length === 1;
  const locked = disabled || bind.isPending;
  const preview = mode === "fake";
  const showForm = expanded || mode === "auth";
  function guidance() {
    if (mode === undefined) return "正在检查本地服务…";
    if (preview)
      return "当前为离线预览，右下角的授权状态为模拟数据。启用平台核验服务后才能绑定真实账号。";
    if (mode !== "auth") return "平台核验服务暂不可用，请检查本地服务连接。";
    if (credentials.isPending) return "正在检查平台授权…";
    if (credentials.isError || !credential) return "无法读取授权状态，请打开平台授权面板重试。";
    if (!ready) return "请检查或重新授权" + platform[credential.platform] + "账号。";
    return "绑定后自动查找直播间。直播监控和作品监控默认关闭，作品监控仅保存设置，尚未启用采集。";
  }
  const valid = validProfileUrl(target, url);
  const existing = !valid && accounts.find((row) => validProfileUrl(row.platform, url));
  return (
    <div
      id="bind"
      tabIndex={-1}
      aria-label="添加平台账号"
      role="group"
      className="surface-panel @container/bind min-w-0 scroll-m-4 space-y-3 p-3 focus:outline-none focus:ring-2 focus:ring-accent @[740px]:p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
        {!accounts.length && mode !== "auth" && (
          <p className="text-sm font-medium">尚未绑定平台账号</p>
        )}
        {mode === "auth" ? (
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            {single ? (
              <PlatformBadge kind={target} />
            ) : (
              <Link2 aria-hidden className="size-4 text-accent" />
            )}
            添加平台账号
          </h3>
        ) : (
          <Button size="compact" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            {!expanded && <Plus aria-hidden />}
            {expanded ? "收起绑定表单" : "添加平台账号"}
          </Button>
        )}
        {mode === "auth" && !ready && !credentials.isPending ? (
          <Button
            size="compact"
            className="text-accent"
            aria-haspopup="dialog"
            onClick={() => setPanel(target)}
          >
            <ShieldCheck aria-hidden />
            平台授权
          </Button>
        ) : null}
      </div>
      {!accounts.length && mode === "auth" && (
        <p className="text-sm text-secondary">尚未绑定平台账号</p>
      )}
      <p id="binding-guidance" role="status" className="text-xs leading-5 text-secondary">
        {(mode === undefined || (mode === "auth" && credentials.isPending)) && (
          <Spinner className="mr-1.5 inline size-3.5 text-accent" />
        )}
        {guidance()}
      </p>
      {showForm ? (
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (valid && !locked && ready) bind.mutate();
          }}
        >
          <div
            className={cn(
              "grid items-end gap-2",
              single
                ? "@[324px]/bind:grid-cols-[minmax(0,1fr)_auto]"
                : "@[510px]/bind:grid-cols-[auto_minmax(0,1fr)_auto]",
            )}
          >
            {!single && (
              <Select
                aria-label="平台"
                className="w-full min-w-28"
                disabled={locked}
                value={target}
                onChange={(event) => {
                  setSelected(event.target.value === "douyin" ? "douyin" : "bilibili");
                  setUrl("");
                  setKey(newIdempotencyKey());
                  bind.reset();
                }}
              >
                {available.map((p) => (
                  <option key={p} value={p}>
                    {platform[p]}
                  </option>
                ))}
              </Select>
            )}
            <Input
              aria-label="博主主页地址"
              className="min-w-0"
              required
              type="url"
              aria-invalid={!!url && !valid}
              aria-describedby={url && !valid ? "profile-help" : "binding-guidance"}
              maxLength={512}
              value={url}
              disabled={locked}
              placeholder={
                single
                  ? "粘贴" + platform[target] + "个人主页链接"
                  : target === "bilibili"
                    ? "https://space.bilibili.com/数字UID"
                    : "https://www.douyin.com/user/sec_uid"
              }
              onChange={(e) => {
                const value = e.target.value;
                const detected = available.find((kind) => validProfileUrl(kind, value));
                if (detected) setSelected(detected);
                setUrl(value);
                setKey(newIdempotencyKey());
                bind.reset();
              }}
            />
            <Button
              variant="primary"
              type="submit"
              loading={bind.isPending}
              loadingLabel="核验中"
              disabled={locked || !valid || !ready}
            >
              核验并绑定
            </Button>
          </div>
          {url && !valid && (
            <p id="profile-help" className="text-xs text-warning">
              {existing
                ? "已绑定" + platform[existing.platform] + "账号。如需更换，请点对应账号旁的铅笔。"
                : "请粘贴个人主页或官方分享短链，可保留分享参数。直播间链接不可用。"}
            </p>
          )}
          <Failure error={bind.error} />
        </form>
      ) : null}
    </div>
  );
}

function roomNumber(kind: Account["platform"], input: string) {
  const text = input.trim();
  const base = roomBase(kind);
  if (/^[1-9][0-9]{0,31}$/.test(text)) return text;
  if (!text.startsWith(base)) return "";
  return /^([1-9][0-9]{0,31})\/?(?:[?#].*)?$/.exec(text.slice(base.length))?.[1] ?? "";
}

export function RoomBinding({
  account,
  disabled,
  canManage,
  status,
}: {
  account: Account;
  disabled: boolean;
  canManage: boolean;
  status: string;
}) {
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const [key, setKey] = useState(newIdempotencyKey);
  const [open, setOpen] = useState(false);
  const current = roomNumberFor(account);
  const manual = account.room_id_source === "MANUAL";
  const [input, setInput] = useState(current ?? "");
  const number = roomNumber(account.platform, input);
  const save = useMutation({
    mutationFn: () => saveManualRoom(account, csrfToken, number),
    onSuccess: () => setOpen(false),
    onSettled: () => client.invalidateQueries({ queryKey: root }),
  });
  const refresh = useMutation({
    mutationFn: () => refreshBinding(account, csrfToken, key),
    onSuccess: () => setKey(newIdempotencyKey()),
    onSettled: () => client.invalidateQueries({ queryKey: root }),
  });
  const verified = account.room_binding_state === "VERIFIED";
  const resolving = account.room_binding_state === "RESOLVING";
  const editable = canManage && !verified && !resolving && (!current || manual);
  const busy = disabled || refresh.isPending || save.isPending;
  const checking = refresh.isPending || resolving;
  const refreshLabel = current
    ? refresh.isPending
      ? "正在核验直播间"
      : "重新核验直播间"
    : refresh.isPending
      ? "正在查询…"
      : "重新解析直播间";
  const labelId = useId();
  const roomLabel = account.platform === "douyin" ? "长期直播间" : "标准直播间";
  const editLabel = current ? "修改直播间" : "手动添加直播间";
  const empty = !current && account.room_binding_state === "UNRESOLVED";
  const StateIcon = verified ? CircleCheck : empty ? CircleMinus : CircleAlert;
  const stateText = checking
    ? current
      ? "核验中"
      : "解析中"
    : manual && !verified
      ? "待核验"
      : status;
  const iconButton =
    "size-7 @max-[340px]/account:size-6 @max-[270px]/account:size-[22px] [&_svg]:size-3.5 hover:bg-accent-soft hover:text-accent";
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (save.isPending) return;
        if (next) {
          setInput(current ?? "");
          save.reset();
        }
        setOpen(next);
      }}
    >
      <div
        role="group"
        aria-labelledby={labelId}
        className="flex min-w-0 items-center gap-3 whitespace-nowrap text-xs @max-[340px]/account:gap-1.5 @max-[306px]/account:text-[11px] @max-[270px]/account:gap-1"
      >
        <span id={labelId} className="shrink-0 text-secondary">
          {roomLabel}
        </span>
        <div className="flex min-w-0 flex-1 items-center gap-1 @max-[306px]/account:gap-0.5">
          <span
            role="status"
            className={cn(
              "inline-flex shrink-0 items-center gap-1 font-medium @max-[306px]/account:gap-0.5",
              verified ? "text-success" : empty ? "text-secondary" : "text-warning",
            )}
          >
            {resolving && !refresh.isPending ? (
              <Spinner className="size-3.5 text-accent" />
            ) : (
              <StateIcon className="size-3.5" aria-hidden />
            )}
            {stateText}
          </span>
          <span
            title={current ?? undefined}
            className="ml-auto min-w-0 overflow-x-auto text-right font-medium tabular-nums [scrollbar-width:none] @max-[280px]/account:font-mono @max-[280px]/account:tracking-[-0.06em] @[340px]/account:text-sm"
          >
            {current ?? "—"}
          </span>
          {editable ? (
            <div className="inline-flex shrink-0 items-center">
              <DialogTrigger asChild>
                <Button
                  variant="ghost"
                  size="iconCompact"
                  className={iconButton}
                  title={editLabel}
                  aria-label={editLabel}
                  disabled={busy}
                >
                  <Pencil aria-hidden />
                </Button>
              </DialogTrigger>
              <Button
                variant="ghost"
                size="iconCompact"
                className={cn(iconButton, "text-accent")}
                title={refreshLabel}
                aria-label={refreshLabel}
                loading={refresh.isPending}
                disabled={busy}
                onClick={() => refresh.mutate()}
              >
                <RefreshCw aria-hidden />
              </Button>
            </div>
          ) : (
            current && <CopyValue label="直播间号" value={current} />
          )}
        </div>
      </div>
      <Failure error={refresh.error} />
      <DialogContent variant="form">
        <DialogHeader>
          <DialogTitle icon={manual ? Pencil : Link2}>
            {manual ? "修改" : "手动添加"}
            {platform[account.platform]}直播间
          </DialogTitle>
        </DialogHeader>
        <form
          className="flex min-h-0 flex-1 flex-col"
          onSubmit={(event) => {
            event.preventDefault();
            if (number && !busy && number !== current) save.mutate();
          }}
        >
          <DialogBody>
            <DialogDescription className="mt-2 text-sm text-secondary">
              {account.platform === "douyin"
                ? "请填写长期直播间号（web_rid），不要填单场直播 ID。"
                : "请填写标准直播间号，不支持短号。"}
              也可粘贴直播间直链。
            </DialogDescription>
            <label className="block text-sm">
              直播间号或链接
              <Input
                className="mt-1.5"
                value={input}
                onChange={(event) => setInput(event.target.value)}
                autoComplete="off"
                placeholder={roomBase(account.platform) + "123456"}
                aria-invalid={!!input && !number}
                disabled={busy}
              />
            </label>
            {input && !number ? (
              <p role="alert" className="text-sm text-danger">
                请输入有效的{platform[account.platform]}直播间号或对应平台的直链。
              </p>
            ) : null}
            <p className="text-xs text-muted">
              核验成功后将自动替换手填值并锁定。未查到时保留原值。
            </p>
            <Failure error={save.error} />
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" disabled={save.isPending}>
                取消
              </Button>
            </DialogClose>
            <Button
              variant="primary"
              type="submit"
              loading={save.isPending}
              loadingLabel="保存中"
              disabled={!number || number === current || busy}
            >
              保存直播间
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
