import { PanelHeading } from "../../components/PanelHeader";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { useState } from "react";
import {
  loadDeepSeekCredential,
  publishDeepSeekCredential,
  type SharedCredentialState,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
} from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { InlineLoading } from "../../components/ui/skeleton";
import { newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";

const queryKey = ["external-services", "deepseek-credential"] as const;

function CredentialEditor({ state, finish }: { state: SharedCredentialState; finish: () => void }) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [base] = useState(state.published_revision ?? 0);
  const [key, setKey] = useState(newIdempotencyKey);
  const [apiKey, setApiKey] = useState("");
  const [confirm, setConfirm] = useState(false);
  const stale = base !== (state.published_revision ?? 0);
  const valid = !!apiKey && !/\s/.test(apiKey);
  const mutation = useMutation({
    mutationFn: (key: string) =>
      publishDeepSeekCredential({ base_revision: base, api_key: apiKey }, csrfToken, key),
    onSuccess: (updated) => {
      setApiKey("");
      client.setQueryData(queryKey, updated);
      finish();
      void client.invalidateQueries({ queryKey: ["external-services"] });
    },
  });
  return (
    <>
      <DialogHeader>
        <DialogTitle icon={KeyRound}>设置 DeepSeek 密钥</DialogTitle>
      </DialogHeader>
      <DialogBody>
        <DialogDescription>
          所有 DeepSeek 服务共用一个密钥。密钥单独保存，后台加载后生效。
        </DialogDescription>
        {state.credential_configured && (
          <p className="mt-2 text-xs text-secondary">
            已加密保存 V{state.published_revision} ·{" "}
            {state.loaded_revision ? `后台使用 V${state.loaded_revision}` : "等待后台加载"}
          </p>
        )}
        <label className="mt-5 block space-y-1.5 text-sm font-medium">
          新 API Key
          <Input
            aria-label="DeepSeek API Key"
            type="password"
            autoCapitalize="none"
            spellCheck={false}
            autoComplete="new-password"
            maxLength={4096}
            disabled={mutation.isPending}
            value={apiKey}
            placeholder="输入完整 API Key"
            onChange={(event) => {
              setApiKey(event.target.value);
              setKey(newIdempotencyKey());
              setConfirm(false);
              mutation.reset();
            }}
          />
        </label>
        {apiKey && !valid && (
          <p role="alert" className="mt-2 text-sm text-danger">
            凭据不能包含空白字符。
          </p>
        )}
        {stale && (
          <p role="alert" className="mt-3 text-sm text-warning">
            凭据版本已变化，请重新打开。
          </p>
        )}
        {mutation.error && (
          <p role="alert" className="mt-3 text-sm text-danger">
            {mutation.error.message}
          </p>
        )}
        {confirm && (
          <p className="mt-3 rounded-md bg-surface-muted p-3 text-sm text-secondary">
            确认{base ? "更换" : "保存"}所有 DeepSeek 服务共用的密钥？原授权范围继续生效。
          </p>
        )}
      </DialogBody>
      <DialogFooter>
        <DialogClose asChild>
          <Button disabled={mutation.isPending}>取消</Button>
        </DialogClose>
        <Button
          variant="primary"
          loading={mutation.isPending}
          disabled={!valid || stale || mutation.isPending}
          onClick={() => (confirm ? mutation.mutate(key) : setConfirm(true))}
        >
          {confirm ? "确认保存密钥" : "保存密钥"}
        </Button>
      </DialogFooter>
    </>
  );
}

export function DeepSeekCredentialCard() {
  const [open, setOpen] = useState(false);
  const query = useQuery({ queryKey, queryFn: ({ signal }) => loadDeepSeekCredential(signal) });
  const state = query.isError || query.isPaused ? undefined : query.data;
  const loaded =
    state?.credential_configured &&
    !!state.loaded_revision &&
    state.loaded_revision === state.published_revision;
  return (
    <section className="flex items-center justify-between gap-3 py-4">
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <PanelHeading icon={KeyRound}>DeepSeek 密钥</PanelHeading>
          {state && (
            <StatusBadge tone={loaded ? "success" : "warning"}>
              {!state.credential_configured
                ? "未配置"
                : loaded
                  ? "后台已加载"
                  : "已保存，等待后台加载"}
            </StatusBadge>
          )}
        </div>
        <p className="text-xs leading-5 text-secondary">所有 DeepSeek 服务共用一个 API Key。</p>
        {query.isPending && <InlineLoading label="读取凭据状态" />}
        {query.isError && (
          <ReadFailure
            name="DeepSeek 凭据"
            retry={() => {
              void query.refetch();
            }}
          />
        )}
      </div>
      <Button
        size="compact"
        variant={state?.credential_configured ? "secondary" : "primary"}
        disabled={!state}
        onClick={() => setOpen(true)}
      >
        {state?.credential_configured ? "更换密钥" : "配置密钥"}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        {state && open && (
          <DialogContent variant="form" onInteractOutside={(event) => event.preventDefault()}>
            <CredentialEditor state={state} finish={() => setOpen(false)} />
          </DialogContent>
        )}
      </Dialog>
    </section>
  );
}
