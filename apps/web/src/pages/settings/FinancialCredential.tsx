import { financialReadiness, readinessTone } from "./configReadiness";
import { SettingRow, StateText } from "./SettingsUi";
import { ChartNoAxesCombined } from "lucide-react";
import { CredentialDialog } from "./CredentialDialog";
import { CredentialImpact } from "./ServiceDetails";
import { credentialFailure, verifyCredentialSession } from "./credentialSession";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { useState } from "react";
import {
  loadFinancialCredentials,
  publishFinancialCredential,
  type ExternalServicesState,
  type FinancialCredentialState,
  type ServiceCatalogEntry,
} from "../../api/externalServices";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import {
  DialogBody,
  DialogClose,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../../components/ui/dialog";
import { newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";

const queryKey = ["external-services", "financial-credentials"] as const;

function Editor({
  data,
  service,
  state,
  finish,
}: {
  data: ExternalServicesState;
  service: ServiceCatalogEntry;
  state: FinancialCredentialState;
  finish: () => void;
}) {
  const { csrfToken, isCurrentSession } = useSession();
  const client = useQueryClient();
  const [base] = useState(state.revision);
  const [fields, setFields] = useState<Record<string, string>>({});
  const [confirm, setConfirm] = useState(false);
  const [key, setKey] = useState(newIdempotencyKey);
  const stale = state.revision !== base;
  const valid =
    service.credential_fields.length > 0 &&
    service.credential_fields.every((name) => /^\S+$/u.test(fields[name] ?? ""));
  const mutation = useMutation({
    mutationKey: ["service-credential", state.provider],
    gcTime: 0,
    retry: false,
    networkMode: "always",
    mutationFn: async () => {
      await verifyCredentialSession(csrfToken, isCurrentSession);
      return publishFinancialCredential(
        { provider: state.provider, base_revision: base, fields },
        csrfToken,
        key,
      );
    },
    onSuccess: (next) => {
      setFields({});
      if (!isCurrentSession()) return;
      client.setQueryData<FinancialCredentialState[]>(queryKey, (items) =>
        items?.map((item) =>
          item.provider === next.provider && item.revision < next.revision ? next : item,
        ),
      );
      finish();
      void client.invalidateQueries({ queryKey: ["system", "overview"] });
      void client.invalidateQueries({ queryKey });
    },
    onError: () => {
      setFields({});
      setConfirm(false);
      if (isCurrentSession()) void client.invalidateQueries({ queryKey });
    },
  });
  return (
    <>
      <DialogHeader>
        <DialogTitle icon={KeyRound}>{service.name} 凭据</DialogTitle>
      </DialogHeader>
      <DialogBody>
        <DialogDescription>
          凭据单独加密保存，保存后不回显。不会切换数据源、启用服务或发起请求。
        </DialogDescription>
        <CredentialImpact data={data} provider={state.provider} />
        <div className="mt-4 space-y-4">
          {service.credential_fields.map((name) => (
            <label key={name} className="block space-y-1.5 text-sm font-medium">
              {name}
              <Input
                type="password"
                autoComplete="new-password"
                autoCapitalize="none"
                spellCheck={false}
                maxLength={4096}
                disabled={mutation.isPending}
                placeholder={base ? "请输入新的 " + name : "请输入 " + name}
                value={fields[name] ?? ""}
                onChange={(event) => {
                  setFields({ ...fields, [name]: event.target.value });
                  setConfirm(false);
                  setKey(newIdempotencyKey());
                  mutation.reset();
                }}
              />
            </label>
          ))}
        </div>
        {Object.values(fields).some((value) => /\s/u.test(value)) && (
          <p role="alert" className="mt-3 text-sm text-danger">
            凭据不能包含空白字符。
          </p>
        )}
        {stale && (
          <p role="alert" className="mt-3 text-sm text-warning">
            凭据已更新，请重新打开。
          </p>
        )}
        {mutation.error && (
          <p role="alert" className="mt-3 text-sm text-danger">
            {credentialFailure(mutation.error)}
          </p>
        )}
        {confirm && (
          <p className="mt-3 rounded-md bg-surface-muted p-3 text-sm text-secondary">
            确认{base ? "替换" : "保存"} {service.name}{" "}
            的全部凭据？凭据独立保存，放弃其他修改不会撤销此次修改。
          </p>
        )}
      </DialogBody>
      <DialogFooter>
        <DialogClose asChild>
          <Button disabled={mutation.isPending}>取消</Button>
        </DialogClose>
        <Button
          variant="primary"
          disabled={stale || !valid || mutation.isPending}
          loading={mutation.isPending}
          onClick={() => (confirm ? mutation.mutate() : setConfirm(true))}
        >
          {confirm ? "确认保存" : "保存凭据"}
        </Button>
      </DialogFooter>
    </>
  );
}

export function FinancialKey({
  data,
  state,
  service,
}: {
  data: ExternalServicesState;
  state: FinancialCredentialState;
  service: ServiceCatalogEntry;
}) {
  return (
    <CredentialDialog target={service.provider} name={service.name} primary={!state.revision}>
      {(finish) => <Editor data={data} state={state} service={service} finish={finish} />}
    </CredentialDialog>
  );
}

export function FinancialCredential({
  data,
  service,
}: {
  data: ExternalServicesState;
  service: ServiceCatalogEntry;
}) {
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => loadFinancialCredentials(signal),
    staleTime: 30000,
  });
  const state =
    query.isError || query.isPaused
      ? undefined
      : query.data?.find((item) => item.provider === service.provider);
  const info = state ? financialReadiness(state) : undefined;
  const description =
    service.provider === "longbridge" ? "港美股只读 · 不计费" : "A 股行情与财务数据";
  return (
    <SettingRow
      icon={ChartNoAxesCombined}
      title={service.name}
      description={
        <>
          {description}
          {(info?.status === "配置异常" || info?.status === "状态待确认") && (
            <p className="text-warning">{info.detail}</p>
          )}
        </>
      }
      value={
        info && (
          <StateText tone={info.status === "未配置" ? "neutral" : readinessTone(info.status)}>
            {info.status}
          </StateText>
        )
      }
      action={
        state ? (
          <FinancialKey data={data} state={state} service={service} />
        ) : query.isPending ? (
          <span className="text-xs text-secondary">读取中</span>
        ) : (
          <Button size="compact" onClick={() => void query.refetch()}>
            凭据状态不可用，重试
          </Button>
        )
      }
    />
  );
}
