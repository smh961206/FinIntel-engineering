import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2, RefreshCw, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { listCredentials } from "../api/credentials";
import { bindAccount, refreshBinding, type Account, type Creator } from "../api/creators";
import { queryKeys } from "../api/queryKeys";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Select } from "../components/ui/select";
import { usePlatformAuthPanel } from "../components/platformAuthContext";
import { cn, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { platform, root } from "./creatorConfig";
import { Failure } from "./creatorUi";

export function BindForm({
  mode,
  creator,
  accounts,
  disabled,
}: {
  mode: string | null;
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
        publication_enabled: true,
      });
    },
    onSuccess: () => {
      setUrl("");
      setKey(newIdempotencyKey());
    },
    onSettled: () => client.invalidateQueries({ queryKey: root }),
  });
  if (!target) return null;
  const locked = disabled || bind.isPending;
  const preview = mode === "fake";
  const showForm = expanded || mode === "auth";
  function guidance() {
    if (preview)
      return "当前为离线预览，右下角的授权状态为模拟数据。启用平台核验服务后才能绑定真实账号。";
    if (mode !== "auth") return "平台核验服务暂不可用，请检查本地服务连接。";
    if (credentials.isPending) return "正在检查平台授权…";
    if (credentials.isError || !credential) return "无法读取授权状态，请打开平台授权面板重试。";
    if (!ready) return "请检查或重新授权" + platform[credential.platform] + "账号。";
    return "绑定后开启作品监控，直播平台需单独选择。";
  }
  const valid =
    target === "bilibili"
      ? /^https:\/\/space\.bilibili\.com\/[1-9][0-9]*\/?$/.test(url.trim())
      : /^https:\/\/www\.douyin\.com\/user\/[A-Za-z0-9_-]+\/?$/.test(url.trim());
  return (
    <div className="surface-panel space-y-4 p-4 sm:p-5">
      {mode === "auth" ? (
        <h3 className="flex items-center gap-2 font-semibold">
          <Link2 aria-hidden className="size-4 text-accent" />
          添加平台账号
        </h3>
      ) : (
        <Button size="compact" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? "收起绑定表单" : "添加平台账号"}
        </Button>
      )}
      <div
        className={cn(
          "flex flex-wrap items-center justify-between gap-2 text-xs text-secondary",
          !ready && "rounded-lg bg-surface-muted px-3 py-2.5",
        )}
      >
        <p role="status">{guidance()}</p>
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
      {showForm ? (
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (valid && !locked && ready) bind.mutate();
          }}
        >
          <div className="grid gap-3 @[580px]:grid-cols-[auto_minmax(0,1fr)_auto] @[580px]:items-end">
            <label className="grid gap-1 text-sm">
              平台
              <Select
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
            </label>
            <label className="grid min-w-[min(100%,13rem)] flex-1 gap-1 text-sm">
              博主主页地址
              <Input
                required
                type="url"
                aria-invalid={!!url && !valid}
                aria-describedby="profile-help"
                maxLength={512}
                value={url}
                disabled={locked}
                placeholder={
                  target === "bilibili"
                    ? "https://space.bilibili.com/数字UID"
                    : "https://www.douyin.com/user/sec_uid"
                }
                onChange={(e) => {
                  setUrl(e.target.value);
                  setKey(newIdempotencyKey());
                  bind.reset();
                }}
              />
            </label>
            <Button variant="primary" type="submit" disabled={locked || !valid || !ready}>
              {bind.isPending ? "正在核验…" : "核验并绑定"}
            </Button>
          </div>
          <p
            id="profile-help"
            className={cn("text-xs", url && !valid ? "text-warning" : "text-muted")}
          >
            {url && !valid
              ? "请使用该平台的个人主页直链，去掉问号后的分享参数。直播间链接不可用。"
              : "请粘贴博主个人主页链接，直播间标识由系统自动解析。"}
          </p>
          <Failure error={bind.error} />
        </form>
      ) : null}
    </div>
  );
}

export function RefreshRoom({ account, disabled }: { account: Account; disabled: boolean }) {
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const [key, setKey] = useState(newIdempotencyKey);
  const refresh = useMutation({
    mutationFn: () => refreshBinding(account, csrfToken, key),
    onSuccess: () => setKey(newIdempotencyKey()),
    onSettled: () => client.invalidateQueries({ queryKey: root }),
  });
  return (
    <div>
      <Button
        size="compact"
        disabled={disabled || refresh.isPending}
        onClick={() => refresh.mutate()}
      >
        <RefreshCw aria-hidden className={refresh.isPending ? "animate-spin" : ""} />
        {refresh.isPending ? "正在解析…" : "重新解析直播间"}
      </Button>
      <Failure error={refresh.error} />
    </div>
  );
}
