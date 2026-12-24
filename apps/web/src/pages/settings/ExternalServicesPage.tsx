import { useSaveShortcut } from "../../lib/useSaveShortcut";
import { PanelHeading } from "../../components/PanelHeader";
import { VersionedEditorHeader } from "../../components/VersionedEditorHeader";
import { VersionHistoryTag } from "../../components/VersionHistoryTag";
import { VersionRollbackButton } from "../../components/VersionRollbackButton";
import { Pagination } from "../../components/Pagination";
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
  Trash2,
} from "lucide-react";
import { useState } from "react";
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
import { InlineLoading } from "../../components/ui/skeleton";
import { PanelLoading } from "../../components/Loading";
import { cn, formatBeijingTime, formatMoney, newIdempotencyKey } from "../../lib/utils";
import { SegmentedControl } from "../../components/ui/segmented-control";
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
            moneyKeys.has(key) && value ? formatMoney(value, row.pricing.currency || "CNY") : value,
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
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const saveButton = useSaveShortcut();
  const [draft, setDraft] = useTabState<Draft | null>("external-service-policy-draft", null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [archivedHistory, setArchivedHistory] = useState(false);
  const [preview, setPreview] = useState<PolicyVersion | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [discard, setDiscard] = useState<(() => void) | null>(null);
  const [discardDraft, setDiscardDraft] = useState<PolicyVersion | null>(null);
  const [notice, setNotice] = useState("");
  const published = data.published;
  const working = draft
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
  const history = useQuery({
    queryKey: [...root, "history"],
    queryFn: ({ signal }) => loadPolicyHistory(signal),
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
      setDraft({
        base: version.base_revision ?? published.revision,
        policy: version.policy,
        saved: version,
        dirty: false,
        key: newIdempotencyKey(),
      });
      setNotice(`草稿 V${version.revision} 已保存`);
      void client.invalidateQueries({ queryKey: [...root, "history"] });
    },
  });
  const publishing = useMutation({
    mutationFn: (version: PolicyVersion) =>
      publishExternalPolicyDraft(version.revision, csrfToken, newIdempotencyKey()),
    onSuccess: async (version) => {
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
      setConfirm(false);
      setNotice("设置已发布");
      await client.invalidateQueries({ queryKey: root });
    },
  });
  const discarding = useMutation({
    mutationFn: (version: PolicyVersion) =>
      discardExternalPolicyDraft(version.revision, csrfToken, newIdempotencyKey()),
    onSuccess: async (_, version) => {
      if (working?.saved?.revision === version.revision) setDraft(null);
      setDiscardDraft(null);
      setNotice(`已丢弃草稿 V${version.revision}`);
      await client.invalidateQueries({ queryKey: [...root, "history"] });
    },
  });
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
    setPreview(null);
    setDraft(null);
    setNotice(`已回滚至 V${target.revision}`);
    await client.invalidateQueries({ queryKey: root });
  }
  const deepseekServices = data.catalog.filter((service) => service.provider === "deepseek");
  const longbridge = data.catalog.find((service) => service.key === "longbridge.financial");
  return (
    <div className="@container space-y-4">
      <section className="editor-toolbar surface-panel p-4">
        <VersionedEditorHeader
          icon={History}
          title="调用策略"
          badges={
            <>
              <VersionHistoryTag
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
                <Button
                  size="compact"
                  variant="ghost"
                  className="gap-1 border-danger/25 px-2 text-danger hover:bg-danger/10 hover:text-danger [&_svg]:size-3.5"
                  disabled={!!working?.dirty || pending}
                  aria-label="丢弃草稿"
                  title={working?.dirty ? "请先保存或放弃未保存的修改" : undefined}
                  onClick={() => setDiscardDraft(saved)}
                >
                  <Trash2 aria-hidden />
                  丢弃草稿
                </Button>
              )}
              {working?.dirty && <Badge className="text-warning">未保存修改</Badge>}
            </>
          }
          description="修改调用策略后先保存草稿，发布后供新请求使用。"
          status={
            <div className="flex flex-wrap items-center gap-2">
              {working?.dirty ? (
                <p role="status" className="text-xs text-warning">
                  当前有未保存修改，保存后才会写入草稿版本。
                </p>
              ) : preview?.state === "retired" ? (
                <p className="text-xs text-secondary">当前为历史版本 V{preview.revision}。</p>
              ) : saved ? (
                <p role="status" className="text-xs text-secondary">
                  草稿 V{saved.revision} 已保存，发布前不影响当前设置。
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
                    })
                  }
                >
                  放弃修改
                </Button>
              )}
              <Button
                ref={saveButton}
                disabled={!working?.dirty || pending || stale}
                loading={saving.isPending}
                onClick={() => {
                  if (working) saving.mutate(working);
                }}
              >
                <Save aria-hidden />
                保存草稿
              </Button>
              <Button
                variant="primary"
                disabled={!saved || !!working?.dirty || pending || stale || !!preview}
                onClick={() => setConfirm(true)}
              >
                <Check aria-hidden />
                发布设置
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
        {(saving.error || publishing.error) && !confirm && (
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
        <DialogContent motion="right-sheet">
          <DialogHeader>
            <DialogTitle icon={History}>版本历史</DialogTitle>
            <DialogDescription>点击版本切换查看，历史版本可回滚为新发布版本。</DialogDescription>
          </DialogHeader>
          <DialogBody>
            <SegmentedControl
              label="历史范围"
              value={archivedHistory}
              onChange={setArchivedHistory}
              options={[
                [false, "可用版本"],
                [true, "已丢弃"],
              ]}
            />
            {archivedHistory && (
              <p className="text-xs text-secondary">仅供查看，不能发布或继续编辑。</p>
            )}
            {history.isPending ? (
              <InlineLoading label="读取版本历史" />
            ) : history.isError && !history.data ? (
              <ReadFailure name="版本历史" retry={() => void history.refetch()} />
            ) : !historyPage.items.length ? (
              <p className="py-6 text-center text-sm text-secondary">
                {archivedHistory ? "暂无已丢弃草稿" : "暂无保存版本。"}
              </p>
            ) : (
              <ol
                aria-label={archivedHistory ? "已丢弃草稿" : "版本历史"}
                key={`${archivedHistory}-${historyPage.controls.page}`}
              >
                {historyPage.items.map((version) => {
                  const state = version.state;
                  const resume = state === "draft" && version.base_revision === published.revision;
                  const selected =
                    preview?.revision === version.revision ||
                    (saved && saved.revision === version.revision) ||
                    (!working &&
                      !preview &&
                      state === "published" &&
                      version.revision === published.revision);
                  return (
                    <li
                      key={`${state}-${version.revision}`}
                      className="relative pb-1 pl-5 last:pb-0 before:absolute before:inset-y-0 before:left-2 before:w-px before:bg-border first:before:top-5 last:before:bottom-auto last:before:h-5 only:before:hidden"
                    >
                      <span
                        aria-hidden
                        className={cn(
                          "absolute left-1 top-4 size-2 rounded-full ring-2 ring-surface",
                          state === "published"
                            ? "bg-success"
                            : state === "draft"
                              ? "bg-warning"
                              : "bg-muted",
                        )}
                      />
                      {archivedHistory ? (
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
                                {formatBeijingTime(
                                  version.created_at ?? version.published_at ?? "",
                                )}
                              </time>
                            )}
                          </button>
                          {state === "draft" && (
                            <Button
                              size="compact"
                              variant="ghost"
                              className="mt-1 gap-1 px-2 text-danger hover:bg-danger/10 hover:text-danger [&_svg]:size-3.5"
                              disabled={!!working?.dirty || pending}
                              aria-label={`丢弃 V${version.revision} 草稿`}
                              onClick={() => setDiscardDraft(version)}
                            >
                              <Trash2 aria-hidden />
                              丢弃
                            </Button>
                          )}
                        </div>
                      )}
                    </li>
                  );
                })}
              </ol>
            )}
          </DialogBody>
          <Pagination {...historyPage.controls} />
        </DialogContent>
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
          if (!discarding.isPending && !open) setDiscardDraft(null);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={TriangleAlert}>丢弃草稿 V{discardDraft?.revision}？</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              丢弃后将切回当前发布设置。草稿快照仍会保留，不能再发布这份草稿。
            </DialogDescription>
            {discarding.error && (
              <p role="alert" className="mt-3 text-sm text-danger">
                {discarding.error.message}
              </p>
            )}
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button disabled={discarding.isPending}>取消</Button>
            </DialogClose>
            <Button
              variant="danger"
              loading={discarding.isPending}
              disabled={!discardDraft || !!working?.dirty}
              onClick={() => discardDraft && discarding.mutate(discardDraft)}
            >
              确认丢弃
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog
        open={confirm}
        onOpenChange={(open) => {
          if (!publishing.isPending) setConfirm(open);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={Check}>发布设置 V{saved?.revision}</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>发布后新请求使用新设置，已有调用记录保留。</DialogDescription>
            <p className="mt-3 text-sm">
              A 股数据源 · {selected === "tushare" ? "Tushare" : "同花顺 Financial-API"}
            </p>
            {publishing.error && (
              <p role="alert" className="mt-3 text-sm text-danger">
                {publishing.error.message}
              </p>
            )}
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button disabled={publishing.isPending}>取消</Button>
            </DialogClose>
            <Button
              variant="primary"
              loading={publishing.isPending}
              disabled={!saved || !!working?.dirty || stale}
              onClick={() => {
                if (saved) publishing.mutate(saved);
              }}
            >
              确认发布
            </Button>
          </DialogFooter>
        </DialogContent>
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
