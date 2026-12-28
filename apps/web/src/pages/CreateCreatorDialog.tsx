import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, UserPlus } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { addCreatorFromProfile, createCreator, previewCreatorProfile } from "../api/creators";
import { listCredentials } from "../api/credentials";
import { getHealth, runtimeMode } from "../api/session";
import { queryKeys } from "../api/queryKeys";
import { usePlatformAuthPanel } from "../components/platformAuthContext";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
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
import { newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { platform, root, validProfileUrl } from "./creatorConfig";
import { Failure } from "./creatorUi";

export function CreateCreatorDialog() {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const navigate = useNavigate();
  const { panel, setPanel } = usePlatformAuthPanel();
  const [open, setOpen] = useState(false);
  const [manual, setManual] = useState(false);
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [live, setLive] = useState(false);
  const [works, setWorks] = useState(false);
  const [key, setKey] = useState(newIdempotencyKey);
  const target = (["bilibili", "douyin"] as const).find((p) => validProfileUrl(p, url));
  const health = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
    enabled: false,
  });
  const connected =
    health.isSuccess && health.data.status === "ok" && runtimeMode(health.data) === "auth";
  const credentials = useQuery({
    queryKey: [...queryKeys.credentials, "platform"],
    queryFn: ({ signal }) => listCredentials(signal),
    enabled: open && !manual && connected && !!target && !panel,
    staleTime: 0,
  });
  const auth = credentials.data?.items.find((c) => c.platform === target);
  const ready =
    connected &&
    credentials.isSuccess &&
    !credentials.isPaused &&
    auth?.state === "valid" &&
    auth.reusable;
  const lookup = useMutation({
    mutationFn: (kind: keyof typeof platform) =>
      previewCreatorProfile(
        { platform: kind, profile_url: url.trim() },
        csrfToken,
        newIdempotencyKey(),
      ),
    onSuccess: (result) => setName(result.nickname ?? ""),
  });
  const preview = lookup.data;
  const create = useMutation({
    mutationFn: async () => {
      if (manual) return (await createCreator(name.trim(), csrfToken, key)).id;
      if (!target || !ready || !preview || preview.owner_id) throw new Error("请重新识别");
      const account = await addCreatorFromProfile(
        {
          platform: target,
          profile_url: url.trim(),
          uid: preview.uid,
          external_id: preview.external_id,
          name: name.trim(),
          live_enabled: live,
          publication_enabled: works,
        },
        csrfToken,
        key,
      );
      return account.creator_id;
    },
    onSuccess: (id) => {
      void client.invalidateQueries({ queryKey: root });
      setOpen(false);
      void navigate("/creators/" + id);
    },
  });
  const pending = lookup.isPending || create.isPending;
  function changed() {
    setKey(newIdempotencyKey());
    create.reset();
  }
  function resetIdentity() {
    lookup.reset();
    setLive(false);
    setWorks(false);
    setName("");
    changed();
  }
  const confirming = manual || !!preview;
  const allowed =
    !pending &&
    (manual || (target && ready && !preview?.owner_id)) &&
    (!confirming || !!name.trim());
  return (
    <Dialog
      open={open && !panel}
      onOpenChange={(value) => {
        if (pending) return;
        if (!value && !create.isError) {
          setManual(false);
          setUrl("");
          resetIdentity();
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
          onSubmit={(e) => {
            e.preventDefault();
            if (!allowed) return;
            if (confirming) create.mutate();
            else if (target) lookup.mutate(target);
          }}
        >
          <DialogBody>
            <DialogDescription>
              {manual
                ? "先创建本地档案，稍后可绑定平台账号。"
                : "粘贴抖音或 B 站个人主页链接，核对后再添加。"}
            </DialogDescription>
            {!manual && (
              <>
                <label className="grid gap-2 text-sm font-medium">
                  博主主页
                  <Input
                    value={url}
                    maxLength={512}
                    required
                    disabled={pending}
                    placeholder="个人主页或官方分享短链"
                    onChange={(e) => {
                      setUrl(e.target.value);
                      resetIdentity();
                    }}
                  />
                </label>
                {url.trim() && !target && (
                  <p role="status" className="text-sm text-warning">
                    请使用个人主页或官方短链，直播间和作品链接不可用。
                  </p>
                )}
                {target && !ready && (
                  <div
                    role="status"
                    className="flex flex-wrap items-center justify-between gap-2 text-sm text-secondary"
                  >
                    {!connected ? (
                      "平台核验暂不可用，可先只建档案。"
                    ) : credentials.isPending ? (
                      "正在核对平台授权…"
                    ) : (
                      <>
                        请检查{platform[target]}授权
                        <Button
                          type="button"
                          size="compact"
                          disabled={pending}
                          onClick={() => {
                            resetIdentity();
                            setPanel(target);
                          }}
                        >
                          查看{platform[target]}授权
                        </Button>
                      </>
                    )}
                  </div>
                )}
                <Failure error={lookup.error} />
                {preview && target && (
                  <div className="grid gap-1 rounded-md bg-surface-muted p-3 text-sm">
                    <strong className="break-words">
                      {platform[target]} · {preview.nickname || "昵称未提供"}
                    </strong>
                    <span className="break-all text-xs text-secondary">UID {preview.uid}</span>
                    {preview.owner_id ? (
                      <Link
                        className="break-words text-accent underline"
                        to={"/creators/" + preview.owner_id}
                        onClick={() => setOpen(false)}
                      >
                        已绑定，查看博主「{preview.owner_name}」
                      </Link>
                    ) : (
                      <span className="text-xs text-secondary">尚未绑定，将创建新档案。</span>
                    )}
                  </div>
                )}
              </>
            )}
            {confirming && !preview?.owner_id && (
              <>
                <label className="grid gap-2 text-sm font-medium">
                  博主名称
                  <Input
                    value={name}
                    required
                    maxLength={120}
                    placeholder="输入博主名称"
                    disabled={pending}
                    onChange={(e) => {
                      setName(e.target.value);
                      changed();
                    }}
                  />
                </label>
                {!manual && (
                  <div className="grid gap-2 text-sm">
                    <label className="flex min-h-9 items-center gap-2">
                      <input
                        type="checkbox"
                        disabled={pending}
                        checked={live}
                        onChange={(e) => {
                          setLive(e.target.checked);
                          changed();
                        }}
                      />
                      直播监控
                    </label>
                    <label className="flex min-h-9 items-center gap-2">
                      <input
                        type="checkbox"
                        disabled={pending}
                        checked={works}
                        onChange={(e) => {
                          setWorks(e.target.checked);
                          changed();
                        }}
                      />
                      作品监控
                      <span className="text-xs text-secondary">仅保存设置，尚未启用采集</span>
                    </label>
                  </div>
                )}
              </>
            )}
            <Failure error={create.error} />
            {create.isError && !manual && (
              <Button type="button" size="compact" onClick={resetIdentity}>
                重新核对主页
              </Button>
            )}
          </DialogBody>
          <DialogFooter>
            <Button
              type="button"
              variant="ghost"
              disabled={pending}
              onClick={() => {
                resetIdentity();
                setManual(!manual);
              }}
            >
              {manual ? "通过主页添加" : "只建档案"}
            </Button>
            <DialogClose asChild>
              <Button type="button" disabled={pending}>
                取消
              </Button>
            </DialogClose>
            {!preview?.owner_id && (
              <Button
                variant="primary"
                type="submit"
                loading={pending}
                loadingLabel={confirming ? "添加中" : "识别中"}
                disabled={!allowed}
              >
                {manual ? "创建档案" : preview ? "确认添加" : "识别主页"}
              </Button>
            )}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
