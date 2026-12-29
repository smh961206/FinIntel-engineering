import { DraftRecovery } from "../../components/DraftRecovery";
import { measureEditor } from "../../lib/stickyOffset";
import { DraftDiscardAction, DraftDiscardConfirmation } from "../../components/DraftDiscard";
import { useSaveShortcut } from "../../lib/useSaveShortcut";
import { PanelHeading } from "../../components/PanelHeader";
import { VersionedEditorHeader } from "../../components/VersionedEditorHeader";
import { VersionHistoryTag } from "../../components/VersionHistoryTag";
import { VersionRollbackButton } from "../../components/VersionRollbackButton";
import { VersionHistorySheet } from "../../components/VersionHistorySheet";
import { discardEffect, useHistoryDiscard } from "../../lib/useHistoryDiscard";
import { usePagination } from "../../lib/usePagination";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  TriangleAlert,
  Bot,
  ChartCandlestick,
  CodeXml,
  Database,
  CircleAlert,
  History,
  Save,
  Check,
} from "lucide-react";
import { useRef, useState } from "react";
import { Navigate, useLocation } from "react-router-dom";
import {
  loadDeepSeekCredential,
  loadExternalServices,
  loadFinancialCredentials,
  discardExternalPolicyDraft,
  loadPolicyHistory,
  publishExternalPolicyDraft,
  rollbackExternalPolicy,
  saveExternalPolicyDraft,
  type ExternalServicesState,
  type PolicyVersion,
  type ServicePolicy,
  type ServiceCatalogEntry,
  type ServiceRegistration,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { Button } from "../../components/ui/button";
import { Badge, StatusBadge } from "../../components/ui/badge";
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
import { PanelLoading } from "../../components/Loading";
import { formatBeijingTime, formatMoney, newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";
import { useTabState } from "../../stores/tabState";
import { ServiceRuntimeConfig } from "./ServiceRuntimeConfig";
import { FinancialCredential } from "./FinancialCredential";
import { DeepSeekCredentialCard } from "./DeepSeekCredentialCard";
import { financialReady } from "./configReadiness";

const root = ["external-services"] as const;
const pricingNames: Record<string, string> = {
  price_version: "价格版本",
  rate_per_hour: "每小时",
  input_per_million: "百万输入 Token",
  output_per_million: "百万输出 Token",
  currency: "币种",
};
const runtimeKeys = new Set(["deepseek.asr", "deepseek.flash", "deepseek.pro"]);
type DiscardRequest = { revision: number; key: string };
type Draft = {
  base: number;
  policy: ServicePolicy;
  key: string;
  saved?: PolicyVersion | null;
  dirty?: boolean;
};
const statusLabels = {
  draft: "草稿",
  published: "已发布",
  retired: "历史版本",
  discarded: "已丢弃",
} as const;

function openPolicy(policy: ServicePolicy, source: ExternalServicesState["a_share_provider"]) {
  return {
    ...policy,
    a_share_provider: policy.a_share_provider ?? source,
    paused: false,
    disabled_provider_ids: [],
    disabled_service_keys: [],
    scope: "authorized" as const,
    scope_ids: [],
    daily_limit: null,
    monthly_limit: null,
  };
}

function billingNote(provider: string) {
  if (provider === "hithink") return "免费，不计费";
  if (provider === "tushare") return "包年，不计费";
  if (provider === "longbridge") return "不计费";
  return null;
}

function ServiceDetails({
  service,
  registrations,
}: {
  service: ServiceCatalogEntry;
  registrations: ServiceRegistration[];
}) {
  const moneyKeys = new Set(["rate_per_hour", "input_per_million", "output_per_million"]);
  const prices = registrations.flatMap((row) =>
    Object.entries(row.pricing)
      .filter(([key]) => pricingNames[key])
      .map(
        ([key, value]) =>
          [
            key,
            moneyKeys.has(key) && value
              ? formatMoney(value, row.pricing.currency || "CNY", "exact")
              : value,
          ] as const,
      ),
  );
  return (
    <div className="space-y-3 px-4 py-4">
      <div className="flex flex-wrap items-center gap-2">
        <h4 className="text-sm font-medium">{service.name}</h4>
        <StatusBadge tone={service.registered_active ? "success" : "neutral"}>
          {service.registered_active ? "已接入" : "待接入"}
        </StatusBadge>
        {billingNote(service.provider) && <Badge>{billingNote(service.provider)}</Badge>}
      </div>
      <p className="text-xs text-secondary">{service.purpose}</p>
      <details className="rounded-lg border border-border px-3 text-sm">
        <summary className="cursor-pointer py-3 font-medium">
          <PanelHeading as="span" icon={CodeXml} className="inline-flex align-middle">
            接口与运行配置
          </PanelHeading>
        </summary>
        <dl className="mb-3 grid grid-cols-[4.5rem_minmax(0,1fr)] gap-x-3 gap-y-2 rounded-lg bg-surface-muted/60 p-3 text-sm sm:grid-cols-[6rem_minmax(0,1fr)] sm:p-4 [&_dd]:break-words">
          <dt className="text-secondary">接口地址</dt>
          <dd className="break-all">{service.endpoint}</dd>
          {service.model_ids.length > 0 && (
            <>
              <dt className="text-secondary">模型</dt>
              <dd>{service.model_ids.join("、")}</dd>
            </>
          )}
          {service.poc && (
            <>
              <dt className="text-secondary">接入验证</dt>
              <dd>{service.poc}</dd>
            </>
          )}
        </dl>
        {service.provider === "deepseek" && (
          <div className="mb-3 space-y-1 text-xs text-secondary">
            {prices.length ? (
              prices.map(([key, value]) => (
                <p key={key}>
                  <span className="text-muted">{pricingNames[key]} </span>
                  {value}
                </p>
              ))
            ) : (
              <p>暂无计费单价</p>
            )}
          </div>
        )}
        {runtimeKeys.has(service.key) ? (
          <ServiceRuntimeConfig
            serviceKey={service.key as "deepseek.asr" | "deepseek.flash" | "deepseek.pro"}
          />
        ) : (
          <p className="text-xs text-secondary">运行配置沿用系统登记的接口和模型。</p>
        )}
      </details>
    </div>
  );
}

function PolicyWorkspace({ data }: { data: ExternalServicesState }) {
  const { csrfToken, isCurrentSession } = useSession();
  const client = useQueryClient();
  const saveButton = useSaveShortcut();
  const [draft, setDraft] = useTabState<Draft | null>("external-service-policy-draft", null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const historyTrigger = useRef<HTMLButtonElement>(null);
  const [archivedHistory, setArchivedHistory] = useState(false);
  const [preview, setPreview] = useState<PolicyVersion | null>(null);
  const [discard, setDiscard] = useState<(() => void) | null>(null);
  const [discardDraft, setDiscardDraft] = useState<DiscardRequest | null>(null);
  const [notice, setNotice] = useState("");
  const published = data.published;
  const [restoredKey] = useState(() => draft?.key);
  const restore = draft?.key === restoredKey && draft?.dirty === false ? draft.saved : null;
  const history = useQuery({
    refetchOnMount: restore ? "always" : true,
    queryKey: [...root, "history"],
    queryFn: ({ signal }) => loadPolicyHistory(signal),
  });
  const confirmed =
    restore && history.isSuccess && history.isFetchedAfterMount
      ? history.data.items.find(
          (version) =>
            version.revision === restore.revision &&
            version.state === "draft" &&
            (version.base_revision ?? published.revision) === draft?.base,
        )
      : undefined;
  const working = restore
    ? confirmed && draft
      ? {
          ...draft,
          saved: confirmed,
          policy: openPolicy(
            {
              ...confirmed.policy,
              routes: confirmed.policy.routes ?? published.policy.routes ?? {},
            },
            data.a_share_provider,
          ),
        }
      : null
    : draft
      ? { ...draft, saved: draft.saved ?? null, dirty: draft.dirty ?? true }
      : null;
  const policy = preview?.policy ?? working?.policy ?? published.policy;
  const selected = policy.a_share_provider ?? data.a_share_provider;
  const stale = working !== null && working.base !== published.revision;
  const saved = working?.saved?.state === "draft" ? working.saved : null;
  const displayed = preview ?? saved ?? published;
  const credentials = useQuery({
    queryKey: ["external-services", "financial-credentials"],
    queryFn: ({ signal }) => loadFinancialCredentials(signal),
  });
  const deepseek = useQuery({
    queryKey: ["external-services", "deepseek-credential"],
    queryFn: ({ signal }) => loadDeepSeekCredential(signal),
  });
  const historyItems = (history.data?.items ?? []).filter((item) =>
    archivedHistory ? item.state === "discarded" : item.state !== "discarded",
  );
  const historyPage = usePagination(
    historyItems,
    archivedHistory ? "services.policy.discarded.page" : "services.policy.history.page",
    "",
    10,
  );
  const { discarded, markDiscarded } = useHistoryDiscard(historyOpen, historyPage.items);
  const saving = useMutation({
    mutationKey: ["save-draft", "external-service-policy-draft"],
    mutationFn: (value: Draft) =>
      saveExternalPolicyDraft(
        value.base,
        openPolicy(value.policy, data.a_share_provider),
        csrfToken,
        value.key,
      ),
    onSuccess: (version) => {
      if (!isCurrentSession()) return;
      setDraft({
        base: version.base_revision ?? published.revision,
        policy: version.policy,
        saved: version,
        dirty: false,
        key: newIdempotencyKey(),
      });
      // 用户只执行一次“保存设置”；保存成功后立即发布，不再要求二次确认。
      publishing.mutate(version);
    },
  });
  const publishing = useMutation({
    mutationFn: (version: PolicyVersion) =>
      publishExternalPolicyDraft(version.revision, csrfToken, newIdempotencyKey()),
    onSuccess: async (version) => {
      if (!isCurrentSession()) return;
      client.setQueryData<ExternalServicesState>(root, (current) =>
        current
          ? {
              ...current,
              published: version,
              a_share_provider: version.policy.a_share_provider ?? current.a_share_provider,
            }
          : current,
      );
      setPreview(null);
      setDraft(null);
      setNotice("设置已保存");
      await client.invalidateQueries({ queryKey: root });
    },
  });
  const discarding = useMutation({
    mutationFn: ({ revision, key }: DiscardRequest) =>
      discardExternalPolicyDraft(revision, csrfToken, key),
    onSuccess: async (_, { revision }) => {
      if (!isCurrentSession()) return;
      if (saved?.revision === revision) {
        setDraft(null);
        saving.reset();
        publishing.reset();
      }
      setDiscardDraft(null);
      if (historyOpen) markDiscarded(revision);
      else setNotice(`已丢弃草稿 V${revision}`);
      await client.invalidateQueries({ queryKey: [...root, "history"] });
    },
  });
  function confirmDiscard(revision: number) {
    discarding.reset();
    setDiscardDraft({ revision, key: newIdempotencyKey() });
  }
  const pending = saving.isPending || publishing.isPending || discarding.isPending;
  const discardThen = (action: () => void) => {
    if (working?.dirty) setDiscard(() => action);
    else action();
  };
  const update = (next: ServicePolicy) => {
    if (preview) return;
    const normalized = openPolicy(next, data.a_share_provider);
    const savedDraft = working?.saved?.state === "draft" ? working.saved : null;
    const savedSource = savedDraft
      ? openPolicy(savedDraft.policy, data.a_share_provider).a_share_provider
      : null;
    if (savedDraft && normalized.a_share_provider === savedSource) {
      setDraft({
        base: working?.base ?? published.revision,
        policy: normalized,
        saved: savedDraft,
        dirty: false,
        key: newIdempotencyKey(),
      });
    } else if (
      !savedDraft &&
      normalized.a_share_provider === (published.policy.a_share_provider ?? data.a_share_provider)
    ) {
      setDraft(null);
    } else {
      setDraft({
        base: working ? working.base : published.revision,
        policy: normalized,
        saved: savedDraft,
        dirty: true,
        key: newIdempotencyKey(),
      });
    }
    saving.reset();
    publishing.reset();
    setNotice("");
  };
  const loadVersion = (version: PolicyVersion) => {
    if (version.state === "draft") {
      setPreview(null);
      setDraft({
        base: version.base_revision ?? published.revision,
        policy: openPolicy(
          { ...version.policy, routes: version.policy.routes ?? published.policy.routes ?? {} },
          data.a_share_provider,
        ),
        saved: version,
        dirty: false,
        key: newIdempotencyKey(),
      });
    } else if (version.state === "retired") {
      setDraft(null);
      setPreview(version);
    } else {
      setPreview(null);
      setDraft(null);
    }
    setHistoryOpen(false);
    saving.reset();
    publishing.reset();
    setNotice("");
  };
  async function rollbackVersion(reason: string, key: string) {
    if (!preview) throw new Error("历史策略版本不存在");
    const target = preview;
    await rollbackExternalPolicy(
      target.revision,
      { expected_published_revision: published.revision, reason },
      csrfToken,
      key,
    );
    if (!isCurrentSession()) return;
    setPreview(null);
    setDraft(null);
    setNotice(`已回滚至 V${target.revision}`);
    await client.invalidateQueries({ queryKey: root });
  }
  if (restore && !confirmed) {
    return (
      <DraftRecovery
        pending={history.isPending || history.isFetching}
        destination="设置"
        retry={() => void history.refetch()}
        onReturn={() => setDraft(null)}
      />
    );
  }
  const deepseekServices = data.catalog.filter((service) => service.provider === "deepseek");
  const longbridge = data.catalog.find((service) => service.key === "longbridge.financial");
  return (
    <div className="@container space-y-4">
      <section ref={measureEditor} className="editor-toolbar surface-panel p-4">
        <VersionedEditorHeader
          icon={History}
          title="调用策略"
          badges={
            <>
              <VersionHistoryTag
                ref={historyTrigger}
                tone={
                  displayed.state === "published"
                    ? "success"
                    : displayed.state === "draft"
                      ? "warning"
                      : "neutral"
                }
                label={`${statusLabels[displayed.state]} V${displayed.revision}`}
                expanded={historyOpen}
                onClick={() => setHistoryOpen(true)}
              />
              {saved && (
                <DraftDiscardAction
                  revision={saved.revision}
                  disabled={!!working?.dirty || pending}
                  title={working?.dirty ? "请先保存或放弃未保存的修改" : undefined}
                  onClick={() => confirmDiscard(saved.revision)}
                />
              )}
              {working?.dirty && <Badge className="text-warning">未保存修改</Badge>}
            </>
          }
          description={working?.dirty ? undefined : "保存后立即用于新请求，已有调用记录保留。"}
          status={
            <div className="flex flex-wrap items-center gap-2">
              {working?.dirty ? (
                <p role="status" className="text-xs text-warning">
                  当前有未保存修改，保存后立即用于新请求。
                </p>
              ) : preview?.state === "retired" ? (
                <p className="text-xs text-secondary">当前为历史版本 V{preview.revision}。</p>
              ) : saved ? (
                <p role="status" className="text-xs text-secondary">
                  草稿 V{saved.revision} 已保存，点击保存设置后立即发布。
                </p>
              ) : (
                <p className="text-xs text-secondary">
                  当前编辑基线为已发布 V{published.revision}。
                </p>
              )}
              {preview?.state === "retired" && (
                <VersionRollbackButton
                  targetRevision={preview.revision}
                  effect="新请求使用该版本，已有调用记录保留。"
                  disabled={pending}
                  disabledReason={pending ? "请等待当前操作完成" : undefined}
                  onRollback={rollbackVersion}
                />
              )}
            </div>
          }
          actions={
            <>
              {working?.dirty && (
                <Button
                  disabled={pending}
                  onClick={() =>
                    discardThen(() => {
                      setDraft(null);
                      setNotice("");
                      saving.reset();
                      publishing.reset();
                    })
                  }
                >
                  放弃修改
                </Button>
              )}
              <Button
                ref={saveButton}
                variant="primary"
                disabled={!(working?.dirty || saved) || pending || stale || !!preview}
                loading={pending}
                onClick={() => {
                  if (working?.dirty) saving.mutate(working);
                  else if (saved) publishing.mutate(saved);
                }}
              >
                <Save aria-hidden />
                保存设置
              </Button>
            </>
          }
        />
        {stale && (
          <p role="alert" className="mt-3 text-sm text-warning">
            设置已在其他页面更新，请放弃修改后重新编辑。
          </p>
        )}
        {notice && (
          <p role="status" className="mt-3 feedback-success">
            {notice}
          </p>
        )}
        {(saving.error || publishing.error) && (
          <p role="alert" className="mt-2 text-sm text-danger">
            {(saving.error ?? publishing.error)?.message}
          </p>
        )}
      </section>
      <section aria-label="密钥与服务" className="surface-panel overflow-clip">
        <div className="border-b border-border px-4 py-3">
          <PanelHeading icon={Bot}>DeepSeek</PanelHeading>
          <p className="mt-1 text-xs text-secondary">
            所有 DeepSeek 服务共用一个密钥。配置后可查看各服务接口、计费和运行配置。
          </p>
        </div>
        <div className="px-4">
          <DeepSeekCredentialCard />
        </div>
        {deepseek.data?.credential_configured ? (
          <div className="divide-y divide-border border-t border-border">
            {deepseekServices.map((service) => (
              <ServiceDetails
                key={service.key}
                service={service}
                registrations={data.providers.filter((row) =>
                  service.registration_ids.includes(row.id),
                )}
              />
            ))}
          </div>
        ) : (
          <p className="border-t border-border px-4 py-3 text-xs text-secondary">
            配置 DeepSeek 密钥后，可展开查看各项服务。
          </p>
        )}
      </section>

      <section className="surface-panel overflow-clip">
        <div className="border-b border-border px-4 py-3">
          <PanelHeading icon={ChartCandlestick}>财经数据</PanelHeading>
          <p className="mt-1 text-xs text-secondary">
            A 股在同花顺 Financial-API 与 Tushare 中二选一。Longbridge 独立用于港美股。
          </p>
        </div>
        <fieldset className="min-w-0 px-4 py-4" disabled={preview !== null || pending}>
          <legend>
            <PanelHeading as="span" icon={Database} className="text-sm">
              A 股数据源（必选其一）
            </PanelHeading>
          </legend>
          <div className="mt-3 grid gap-3 @xl:grid-cols-2">
            {(["hithink", "tushare"] as const).map((source) => {
              const service = data.catalog.find((entry) => entry.provider === source);
              if (!service) return null;
              const configured = financialReady(credentials.data, source);
              return (
                <div
                  key={source}
                  className={`rounded-lg border px-3 ${selected === source ? "border-accent bg-accent/5" : "border-border"}`}
                >
                  <label className="flex min-w-0 cursor-pointer items-center gap-3 py-3">
                    <input
                      type="radio"
                      name="a-share-provider"
                      value={source}
                      aria-label={service.name}
                      className="size-4 shrink-0 accent-accent"
                      checked={selected === source}
                      onChange={() => update({ ...policy, a_share_provider: source })}
                    />
                    <span className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-medium">
                      {service.name}
                      {source === data.a_share_provider && <Badge>当前 A 股来源</Badge>}
                      {source === selected && source !== data.a_share_provider && (
                        <StatusBadge tone="warning">待保存</StatusBadge>
                      )}
                      <Badge>{billingNote(source)}</Badge>
                    </span>
                  </label>
                  <div className="border-t border-border py-2.5">
                    <FinancialCredential service={service} />
                  </div>
                  {configured && (
                    <div className="border-t border-border">
                      <ServiceDetails
                        service={service}
                        registrations={data.providers.filter((row) =>
                          service.registration_ids.includes(row.id),
                        )}
                      />
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </fieldset>
        {longbridge && (
          <div className="border-t border-border px-4 py-4">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-medium">{longbridge.name}</h3>
              <Badge>不计费</Badge>
            </div>
            <p className="mt-1 text-xs text-secondary">{longbridge.purpose}</p>
            <div className="mt-3">
              <FinancialCredential service={longbridge} />
            </div>
            {financialReady(credentials.data, "longbridge") ? (
              <div className="mt-3 rounded-lg border border-border">
                <ServiceDetails
                  service={longbridge}
                  registrations={data.providers.filter((row) =>
                    longbridge.registration_ids.includes(row.id),
                  )}
                />
              </div>
            ) : (
              <p className="mt-3 text-xs text-secondary">配置密钥后可查看接口和运行配置。</p>
            )}
          </div>
        )}
      </section>

      <Dialog open={historyOpen} onOpenChange={setHistoryOpen}>
        <VersionHistorySheet
          description="点击版本切换查看，历史版本可回滚为新发布版本。"
          archived={archivedHistory}
          onArchivedChange={setArchivedHistory}
          rows={historyPage.items}
          pagination={historyPage.controls}
          triggerRef={historyTrigger}
          query={history}
          discarded={discarded}
          busy={pending}
        >
          {(version) => {
            const state = version.state;
            const resume = state === "draft" && version.base_revision === published.revision;
            const selected =
              preview?.revision === version.revision ||
              (saved && saved.revision === version.revision) ||
              (!working &&
                !preview &&
                state === "published" &&
                version.revision === published.revision);
            return archivedHistory ? (
              <details className="rounded-md border border-border p-2 text-sm">
                <summary className="cursor-pointer wrap-anywhere">
                  <StatusBadge tone="neutral">
                    {statusLabels.discarded} V{version.revision}
                  </StatusBadge>
                  {version.created_at && (
                    <span className="ml-2 text-xs text-secondary">
                      {formatBeijingTime(version.created_at)}
                    </span>
                  )}
                </summary>
                <p className="mt-2 rounded-md bg-surface-muted p-3 text-xs">
                  A 股数据源 ·{" "}
                  {version.policy.a_share_provider === "tushare"
                    ? "Tushare"
                    : "同花顺 Financial-API"}
                </p>
              </details>
            ) : (
              <div className="flex items-start gap-1">
                <button
                  type="button"
                  aria-pressed={selected}
                  aria-label={`${statusLabels[state]} V${version.revision}`}
                  disabled={pending}
                  onClick={() => discardThen(() => loadVersion(version))}
                  className="min-w-0 flex-1 rounded-md border border-transparent p-2 text-left hover:bg-surface-muted aria-pressed:border-accent/30 aria-pressed:bg-accent/5"
                >
                  <span className="flex flex-wrap items-center gap-1.5">
                    <StatusBadge
                      tone={
                        state === "published"
                          ? "success"
                          : state === "draft"
                            ? "warning"
                            : "neutral"
                      }
                    >
                      {statusLabels[state]} V{version.revision}
                    </StatusBadge>
                    {selected && <Check className="ml-auto size-4 text-accent" />}
                  </span>
                  <span className="mt-1 block text-sm wrap-anywhere text-ink">
                    {resume
                      ? "打开草稿继续编辑"
                      : state === "retired"
                        ? "查看历史版本"
                        : state === "draft"
                          ? "查看已保存草稿"
                          : "当前发布版"}
                  </span>
                  <span className="mt-1 block text-xs text-secondary">
                    {version.policy.a_share_provider === "tushare" ? "Tushare" : "同花顺"}
                  </span>
                  {(version.created_at || version.published_at) && (
                    <time
                      dateTime={version.created_at ?? version.published_at ?? undefined}
                      className="mt-1 block text-xs text-secondary tabular-nums"
                    >
                      {formatBeijingTime(version.created_at ?? version.published_at ?? "")}
                    </time>
                  )}
                </button>
                {state === "draft" && (
                  <DraftDiscardAction
                    inHistory
                    revision={version.revision}
                    disabled={!!working?.dirty || pending}
                    title={working?.dirty ? "请先保存或放弃未保存的修改" : undefined}
                    onClick={() => confirmDiscard(version.revision)}
                  />
                )}
              </div>
            );
          }}
        </VersionHistorySheet>
      </Dialog>
      <Dialog
        open={!!discard}
        onOpenChange={(open) => {
          if (!open) setDiscard(null);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={TriangleAlert}>放弃修改？</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>当前未保存的设置修改将丢失。</DialogDescription>
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button>继续编辑</Button>
            </DialogClose>
            <Button
              variant="danger"
              onClick={() => {
                discard?.();
                setDiscard(null);
              }}
            >
              放弃修改
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog
        open={!!discardDraft}
        onOpenChange={(open) => {
          if (!discarding.isPending && !open) {
            setDiscardDraft(null);
            discarding.reset();
          }
        }}
      >
        <DraftDiscardConfirmation
          revision={discardDraft?.revision}
          effect={discardEffect(discardDraft?.revision === displayed.revision, "当前发布设置")}
          error={discarding.error}
          pending={discarding.isPending}
          disabled={!discardDraft || !!working?.dirty}
          onConfirm={() => discardDraft && discarding.mutate(discardDraft)}
        />
      </Dialog>
    </div>
  );
}

export function ExternalServicesPage() {
  const location = useLocation();
  const query = useQuery({
    queryKey: root,
    queryFn: ({ signal }) => loadExternalServices(signal),
    refetchInterval: 30000,
  });
  if (location.hash === "#usage-bills") return <Navigate to="/settings/billing" replace />;
  if (query.isPending) return <PanelLoading label="读取外部服务" />;
  if (!query.data)
    return (
      <section className="surface-panel p-4">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold">
          <CircleAlert aria-hidden className="size-5 text-warning" />
          密钥与服务
        </h2>
        <ReadFailure
          name="外部服务"
          message={query.error.message}
          retry={() => {
            void query.refetch();
          }}
          retrying={query.isFetching}
        />
      </section>
    );
  return <PolicyWorkspace data={query.data} />;
}
