import { CredentialDialog } from "./CredentialDialog";
import { readinessTone, versionStatus } from "./configReadiness";
import { PanelHeading } from "../../components/PanelHeader";
import { CredentialImpact } from "./ServiceDetails";
import { credentialFailure, verifyCredentialSession } from "./credentialSession";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { useState } from "react";
import {
  loadDeepSeekCredential,
  publishDeepSeekCredential,
  type ExternalServicesState,
  type SharedCredentialState,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import {
  DialogClose,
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

function CredentialEditor({
  data,
  state,
  finish,
}: {
  data: ExternalServicesState;
  state: SharedCredentialState;
  finish: () => void;
}) {
  const { csrfToken, isCurrentSession } = useSession();
  const client = useQueryClient();
  const [base] = useState(state.published_revision ?? 0);
  const [key, setKey] = useState(newIdempotencyKey);
  const [apiKey, setApiKey] = useState("");
  const [confirm, setConfirm] = useState(false);
  const stale = base !== (state.published_revision ?? 0);
  const valid = !!apiKey && !/\s/.test(apiKey);
  const mutation = useMutation({
    mutationKey: ["service-credential", "deepseek"],
    gcTime: 0,
    retry: false,
    networkMode: "always",
    mutationFn: async (key: string) => {
      await verifyCredentialSession(csrfToken, isCurrentSession);
      return publishDeepSeekCredential({ base_revision: base, api_key: apiKey }, csrfToken, key);
    },
    onError: () => {
      setApiKey("");
      setConfirm(false);
      if (isCurrentSession()) void client.invalidateQueries({ queryKey });
    },
    onSuccess: (updated) => {
      setApiKey("");
      if (!isCurrentSession()) return;
      client.setQueryData<SharedCredentialState>(queryKey, (current) =>
        (current?.published_revision ?? 0) > (updated.published_revision ?? 0) ? current : updated,
      );
      finish();
      void client.invalidateQueries({ queryKey: ["system", "overview"] });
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
          所有 DeepSeek 服务共用一个密钥。原值不回显，新密钥加密保存并发布，后台加载后生效。
        </DialogDescription>
        {state.credential_configured && (
          <p className="mt-2 text-xs text-secondary">
            已加密保存 V{state.published_revision} ·{" "}
            {state.loaded_revision ? `后台使用 V${state.loaded_revision}` : "等待后台加载"}
          </p>
        )}
        <CredentialImpact data={data} provider="deepseek" />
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
            {credentialFailure(mutation.error)}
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

export function DeepSeekKey({
  data,
  state,
  name,
}: {
  data: ExternalServicesState;
  state: SharedCredentialState;
  name?: string;
}) {
  return (
    <CredentialDialog target="deepseek" name={name} primary={!state.credential_configured}>
      {(finish) => <CredentialEditor data={data} state={state} finish={finish} />}
    </CredentialDialog>
  );
}

export function DeepSeekCredentialCard({ data }: { data: ExternalServicesState }) {
  const query = useQuery({ queryKey, queryFn: ({ signal }) => loadDeepSeekCredential(signal) });
  const state = query.isError || query.isPaused ? undefined : query.data;
  const status = state?.credential_configured
    ? versionStatus(state.published_revision, state.loaded_revision)
    : "未配置";
  return (
    <section className="flex flex-wrap items-center justify-between gap-3 py-3">
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <PanelHeading icon={KeyRound}>DeepSeek</PanelHeading>
          {state && (
            <StatusBadge tone={readinessTone(status)}>
              {status === "已生效" ? "后台已加载" : status}
            </StatusBadge>
          )}
        </div>
        <p className="text-xs leading-5 text-secondary">语音转写和文本分析共用一个 API Key。</p>
        {state?.published_revision && status !== "已生效" && (
          <p className="text-xs text-secondary">
            密钥已发布 V{state.published_revision} ·{" "}
            {state.loaded_revision ? "后台使用 V" + String(state.loaded_revision) : "等待后台加载"}
          </p>
        )}
        {query.isPending && <InlineLoading label="读取凭据状态" />}
        {(query.isError || query.isPaused) && (
          <ReadFailure
            name="DeepSeek 凭据"
            retry={() => {
              void query.refetch();
            }}
          />
        )}
      </div>
      {state && <DeepSeekKey data={data} state={state} />}
    </section>
  );
}
