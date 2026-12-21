import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { useState } from "react";
import {
  loadDeepSeekCredential,
  publishDeepSeekCredential,
  type SharedCredentialState,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { Badge, StatusBadge } from "../../components/ui/badge";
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
        <DialogTitle icon={KeyRound}>DeepSeek 共享密钥</DialogTitle>
      </DialogHeader>
      <DialogBody>
        <DialogDescription>
          ASR、Flash、Search、Fetch、OCR、Pro 共用一个 API
          Key。发布后，后台切换版本时才会使用新密钥。
        </DialogDescription>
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
            确认更换全部 DeepSeek 服务共用的密钥？原授权和预算限制继续生效。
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
          {confirm ? "确认发布共享密钥" : "发布共享密钥"}
        </Button>
      </DialogFooter>
    </>
  );
}

export function DeepSeekCredentialCard() {
  const [open, setOpen] = useState(false);
  const query = useQuery({ queryKey, queryFn: ({ signal }) => loadDeepSeekCredential(signal) });
  const state = query.data;
  return (
    <section className="flex flex-wrap items-center justify-between gap-3 border-b border-border bg-surface-muted/50 px-4 py-3.5 sm:px-5">
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <KeyRound aria-hidden className="size-4 text-accent" />
          <h4 className="text-sm font-medium">DeepSeek 共享密钥</h4>
          {state?.credential_configured && <Badge>已加密保存 V{state.published_revision}</Badge>}
          {state && (
            <StatusBadge
              tone={
                state.credential_configured && state.loaded_revision === state.published_revision
                  ? "success"
                  : "warning"
              }
            >
              {state.credential_configured
                ? state.loaded_revision === state.published_revision
                  ? `后台已使用 V${state.loaded_revision}`
                  : "新密钥待生效"
                : "待配置"}
            </StatusBadge>
          )}
        </div>
        <p className="text-xs text-secondary">
          所有 DeepSeek 服务共用一个 API Key。只在首次配置或更换密钥时填写。
        </p>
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
      <Button size="compact" disabled={!state} onClick={() => setOpen(true)}>
        {state?.credential_configured ? "更换共享密钥" : "配置共享密钥"}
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
