import { BlockedDelete } from "../components/BlockedDelete";
import { isProblemError } from "../api/client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pencil, Trash2 } from "lucide-react";
import { useState } from "react";
import { useCloseDetailTab } from "../stores/useCloseDetailTab";
import { listCredentials } from "../api/credentials";
import {
  archiveCreator,
  replaceAccount,
  previewReplacement,
  unlinkAccount,
  type Account,
  type Creator,
} from "../api/creators";
import { queryKeys } from "../api/queryKeys";
import { usePlatformAuthPanel } from "../components/platformAuthContext";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { Input } from "../components/ui/input";
import { newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { accountIdentifier, platform, root, validProfileUrl } from "./creatorConfig";
import { InlineLoading } from "../components/ui/skeleton";
import { Failure } from "./creatorUi";

type Target = {
  recording?: string | null | undefined;
  creator: Creator;
  account?: Account | undefined;
};
type Props = Target & { disabled: boolean; replace?: boolean };

export function ManagementAction({
  creator,
  account,
  disabled,
  recording = account?.recording_session_id,
  replace = false,
}: Props) {
  const [target, setTarget] = useState<Target | null>(null);
  const [url, setUrl] = useState("");
  const [key, setKey] = useState(newIdempotencyKey);
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const closeDetailTab = useCloseDetailTab();
  const { setPanel } = usePlatformAuthPanel();
  const name = account ? platform[account.platform] + "账号" : "博主";
  const label = (replace ? "更换" : "删除") + name;
  const credentials = useQuery({
    queryKey: [...queryKeys.credentials, "platform"],
    queryFn: ({ signal }) => listCredentials(signal),
    enabled: replace && !!target,
    staleTime: 15000,
  });
  const old = target?.account;
  const credential = credentials.data?.items.find((item) => item.platform === old?.platform);
  const ready = credentials.isSuccess && credential?.state === "valid" && credential.reusable;
  const valid =
    old &&
    validProfileUrl(old.platform, url) &&
    url
      .trim()
      .replace(/[?#].*$/, "")
      .replace(/\/$/, "") !== old.profile_url.replace(/\/$/, "");
  const check = () => void client.invalidateQueries({ queryKey: [...root, "detail", creator.id] });
  const cause = (account ?? creator).delete_blocker;
  const reason = replace
    ? null
    : recording
      ? (cause ?? "请先在直播详情停止录制，等待封存完成后再删除。")
      : cause === undefined
        ? "暂时无法确认删除条件，请刷新后再试。"
        : cause;
  const changed =
    target &&
    (account
      ? target.account?.id !== account.id ||
        target.account.revision !== account.revision ||
        (target.recording ?? null) !== (recording ?? null)
      : target.creator.revision !== creator.revision);
  const preview = useMutation({
    mutationFn: (snapshot: Target) => {
      if (!snapshot.account || !snapshot.recording) throw new Error("场次已变化");
      return previewReplacement(snapshot.account, csrfToken, key, url.trim(), snapshot.recording);
    },
    retry: false,
  });
  const change = useMutation({
    mutationFn: async (snapshot: Target) => {
      if (replace && snapshot.recording && !preview.data) throw new Error("缺少预核验结果");
      if (!snapshot.account) await archiveCreator(snapshot.creator, csrfToken);
      else if (replace)
        await replaceAccount(
          snapshot.account,
          csrfToken,
          key,
          url.trim(),
          snapshot.recording ? preview.data : undefined,
        );
      else await unlinkAccount(snapshot.account, csrfToken);
    },
    retry: false,
    onError: (error) => {
      if (target?.recording && replace) {
        preview.reset();
        check();
        void client.invalidateQueries({ queryKey: ["live"] });
      }
      if (!replace && isProblemError(error) && [404, 409, 412].includes(error.status)) check();
    },
    onSuccess: (_, snapshot) => {
      setTarget(null);
      if (!snapshot.account) {
        closeDetailTab("/creators");
        client.removeQueries({ queryKey: [...root, "detail", snapshot.creator.id] });
      }
      void client.invalidateQueries({ queryKey: ["live"] });
      void client.invalidateQueries({ queryKey: queryKeys.snapshot });
      void client.invalidateQueries({ queryKey: root });
    },
  });
  const pending = change.isPending || preview.isPending;
  const identifier = old && accountIdentifier(old);
  const conflict =
    !replace && isProblemError(change.error) && [404, 409, 412].includes(change.error.status);
  if (reason && !target)
    return (
      <BlockedDelete
        variant={account ? "account" : "creator"}
        label={label}
        reason={reason}
        onCheck={check}
      />
    );
  return (
    <Dialog
      open={!!target}
      onOpenChange={(open) => {
        if (pending) return;
        preview.reset();
        change.reset();
        setTarget(open ? { creator, account, recording } : null);
        setUrl("");
        setKey(newIdempotencyKey());
      }}
    >
      <DialogTrigger asChild>
        <Button
          variant={account ? "ghost" : "danger"}
          size={account ? "iconCompact" : "default"}
          className={
            !account
              ? "@max-[32rem]:h-8 @max-[32rem]:gap-1 @max-[32rem]:px-2 @max-[32rem]:text-xs"
              : replace
                ? ""
                : "text-secondary hover:bg-danger/10 hover:text-danger"
          }
          title={
            replace && disabled
              ? !creator.active
                ? "请先启用博主"
                : "需要可用的平台核验服务"
              : label
          }
          aria-label={label}
          disabled={disabled || pending}
        >
          {replace ? <Pencil aria-hidden /> : <Trash2 aria-hidden />}
          {!account && "删除"}
        </Button>
      </DialogTrigger>
      <DialogContent variant="form">
        <DialogHeader>
          <DialogTitle icon={replace ? Pencil : Trash2}>
            {label}
            {replace ? "" : "？"}
          </DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription className="break-words">
            「{target?.creator.name}」
            {identifier && " · " + identifier.label + " " + identifier.value}
            <br />
            {replace
              ? "新主页核验通过后才会解除原绑定。历史记录仍归原账号，新账号的作品和直播监控默认关闭。"
              : old
                ? "仅解除该平台的绑定并停止对应监控，保留历史记录和其他平台账号。"
                : "将归档博主及全部平台账号，停止所有相关监控并保留历史记录，成功后关闭该档案标签。"}
            {replace && target?.recording && "核验新账号不会停止本场录制。建议下播后再更换。"}
          </DialogDescription>
          {replace &&
            old &&
            (ready ? (
              <label className="block space-y-2 text-sm">
                <span>新{platform[old.platform]}主页</span>
                <Input
                  type="url"
                  value={url}
                  maxLength={512}
                  disabled={pending}
                  placeholder={
                    old.platform === "douyin"
                      ? "https://www.douyin.com/user/sec_uid"
                      : "https://space.bilibili.com/数字UID"
                  }
                  onChange={(e) => {
                    setUrl(e.target.value);
                    setKey(newIdempotencyKey());
                    preview.reset();
                    change.reset();
                  }}
                  aria-invalid={!!url && !valid}
                />
                {url && !valid && (
                  <span className="text-xs text-warning">
                    请输入同平台其他账号的主页或官方分享短链。
                  </span>
                )}
              </label>
            ) : credentials.isPending ? (
              <InlineLoading label="正在检查平台授权" />
            ) : (
              <Button
                onClick={() => {
                  setTarget(null);
                  setPanel(old.platform);
                }}
              >
                检查{platform[old.platform]}授权
              </Button>
            ))}
          {preview.isError && (
            <p role="alert" className="text-sm text-danger">
              无法安全核验新账号，请检查授权和账号归属，下播后再操作。未请求停录。
            </p>
          )}
          {preview.data && !changed && old && (
            <div role="status" className="space-y-1 text-sm break-all">
              <p>
                新{platform[old.platform]}账号 · {preview.data.nickname ?? "昵称未获取"} · UID{" "}
                {preview.data.uid}
              </p>
              <p>身份核验通过，未发现重复绑定。</p>
              <p className="text-danger">
                立即换绑将停止场次 #{preview.data.session_id.slice(0, 8)}{" "}
                并封存。即使换绑失败，本场也不会自动恢复录制。
              </p>
            </div>
          )}
          {!change.error && (reason || changed) && (
            <p role="alert" className="text-sm text-danger">
              {reason ?? "记录已更新，请关闭弹窗并重新核对。"}
            </p>
          )}
          {change.isError && target?.recording && replace && !isProblemError(change.error) && (
            <p role="alert">停录和换绑结果未确认，请重新加载核对，不要重复提交。</p>
          )}
          <Failure
            error={change.error}
            reload={() => {
              setTarget(null);
              void client.invalidateQueries({ queryKey: root });
            }}
          />
        </DialogBody>
        <DialogFooter>
          <Button disabled={pending} onClick={() => setTarget(null)}>
            取消
          </Button>
          <Button
            variant={replace && !preview.data ? "primary" : "danger"}
            loading={pending}
            loadingLabel={target?.recording ? "处理中" : replace ? "核验中" : "删除中"}
            disabled={
              disabled ||
              !!reason ||
              !!changed ||
              conflict ||
              (replace && !!target?.recording && change.isError) ||
              (replace && (!valid || !ready))
            }
            onClick={() => {
              if (!target) return;
              if (replace && target.recording && !preview.data) preview.mutate(target);
              else change.mutate(target);
            }}
          >
            {replace
              ? target?.recording
                ? preview.data
                  ? "停录并换绑"
                  : "核验新账号"
                : "核验并更换"
              : "确认删除"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
