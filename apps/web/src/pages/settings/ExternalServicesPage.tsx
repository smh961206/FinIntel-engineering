import { useSaveShortcut } from "../../lib/useSaveShortcut";
import { PanelHeading } from "../../components/PanelHeader";
import { measureDraft } from "../../lib/stickyOffset";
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
} from "lucide-react";
import { useState } from "react";
import { Link, Navigate, useLocation } from "react-router-dom";
import {
  loadDeepSeekCredential,
  loadExternalServices,
  loadFinancialCredentials,
  loadPolicyHistory,
  publishExternalPolicy,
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
import { formatBeijingTime, newIdempotencyKey } from "../../lib/utils";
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
type Draft = { base: number; policy: ServicePolicy; key: string };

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
  const prices = registrations.flatMap((row) =>
    Object.entries(row.pricing).filter(([key]) => pricingNames[key]),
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
  const [confirm, setConfirm] = useState(false);
  const [discard, setDiscard] = useState(false);
  const [restore, setRestore] = useState<PolicyVersion | null>(null);
  const [notice, setNotice] = useState("");
  const published = data.published;
  const policy = draft?.policy ?? published.policy;
  const selected = policy.a_share_provider ?? data.a_share_provider;
  const stale = draft !== null && draft.base !== published.revision;
  const canPublish = !!draft && !stale;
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
    enabled: historyOpen,
  });
  const historyPage = usePagination(
    history.data?.items ?? [],
    "services.policy.history.page",
    "",
    10,
  );
  const mutation = useMutation({
    mutationKey: ["save-draft", "external-service-policy-draft"],
    mutationFn: (value: Draft) =>
      publishExternalPolicy(
        value.base,
        openPolicy(value.policy, data.a_share_provider),
        csrfToken,
        value.key,
      ),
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
      setDraft(null);
      setConfirm(false);
      setNotice("设置已保存");
      await client.invalidateQueries({ queryKey: root });
    },
  });
  const update = (next: ServicePolicy) => {
    const normalized = openPolicy(next, data.a_share_provider);
    setDraft(
      normalized.a_share_provider === data.a_share_provider
        ? null
        : {
            base: draft ? draft.base : published.revision,
            policy: normalized,
            key: newIdempotencyKey(),
          },
    );
    mutation.reset();
    setNotice("");
  };
  const deepseekServices = data.catalog.filter((service) => service.provider === "deepseek");
  const longbridge = data.catalog.find((service) => service.key === "longbridge.financial");
  return (
    <div className="@container space-y-4">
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
        <fieldset className="min-w-0 px-4 py-4">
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

      <div className="flex flex-wrap items-center gap-2 px-1">
        <Button onClick={() => setHistoryOpen(true)}>
          <History aria-hidden />
          版本历史
        </Button>
        <p className="text-xs text-secondary">
          真实费用汇总和逐笔调用记录在
          <Link to="/settings/billing" className="mx-1 text-accent hover:underline">
            调用账单
          </Link>
          查看。
        </p>
      </div>
      {notice && (
        <p role="status" className="feedback-success">
          {notice}
        </p>
      )}
      {draft && (
        <section
          ref={measureDraft}
          aria-label="设置修改"
          className="draft-actions rounded-lg border border-accent/40 bg-surface px-3 py-3 sm:px-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <StatusBadge tone="warning">有未保存的修改</StatusBadge>
            <div className="flex items-center gap-2">
              <Button disabled={mutation.isPending} onClick={() => setDiscard(true)}>
                放弃修改
              </Button>
              <Button
                variant="primary"
                ref={saveButton}
                disabled={!canPublish || mutation.isPending}
                onClick={() => setConfirm(true)}
              >
                <Save className="@max-sm:hidden" aria-hidden />
                保存设置
              </Button>
            </div>
          </div>
          {stale && (
            <p role="alert" className="mt-3 text-sm text-warning">
              设置已在其他页面更新，请放弃修改后重新编辑。
            </p>
          )}
          {mutation.error && !confirm && (
            <p role="alert" className="mt-2 text-sm text-danger">
              {mutation.error.message}
            </p>
          )}
        </section>
      )}
      <Dialog open={historyOpen} onOpenChange={setHistoryOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle icon={History}>设置历史</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>载入后需确认保存，密钥和单价保持不变。</DialogDescription>
            {history.isPending && <InlineLoading label="正在读取版本" />}
            {history.isError && (
              <ReadFailure
                name="设置历史"
                retry={() => {
                  void history.refetch();
                }}
              />
            )}
            <div className="divide-y divide-border rounded-lg border border-border px-3">
              {historyPage.items.map((version) => (
                <div
                  key={version.revision}
                  className="flex flex-wrap items-center justify-between gap-2 py-3"
                >
                  <div>
                    <div className="flex items-center gap-2 font-medium">
                      V{version.revision}
                      {version.revision === published.revision && (
                        <StatusBadge tone="success">当前版本</StatusBadge>
                      )}
                    </div>
                    <p className="text-xs text-muted">
                      {version.published_at ? formatBeijingTime(version.published_at) : "初始设置"}
                    </p>
                    <p className="mt-1 text-xs text-secondary">
                      {version.policy.a_share_provider
                        ? version.policy.a_share_provider === "tushare"
                          ? "Tushare"
                          : "同花顺"
                        : "沿用当前来源"}
                    </p>
                  </div>
                  <Button
                    size="compact"
                    onClick={() => {
                      setHistoryOpen(false);
                      const next = openPolicy(
                        {
                          ...version.policy,
                          routes: version.policy.routes ?? published.policy.routes ?? {},
                        },
                        data.a_share_provider,
                      );
                      if (draft) setRestore(version);
                      else update(next);
                    }}
                  >
                    载入设置
                  </Button>
                </div>
              ))}
            </div>
          </DialogBody>
          <DialogFooter className="block border-t-0 p-0">
            <Pagination {...historyPage.controls} />
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog open={discard} onOpenChange={setDiscard}>
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={TriangleAlert}>放弃修改？</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>将恢复上次保存的设置。</DialogDescription>
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button>继续编辑</Button>
            </DialogClose>
            <Button
              variant="danger"
              onClick={() => {
                setDraft(null);
                setNotice("");
                mutation.reset();
                setDiscard(false);
              }}
            >
              放弃修改
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {restore && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open) setRestore(null);
          }}
        >
          <DialogContent variant="confirm">
            <DialogHeader>
              <DialogTitle icon={History}>载入历史 V{restore.revision}</DialogTitle>
            </DialogHeader>
            <DialogBody>
              <DialogDescription>当前未保存的修改会被替换。</DialogDescription>
            </DialogBody>
            <DialogFooter>
              <DialogClose asChild>
                <Button>取消</Button>
              </DialogClose>
              <Button
                variant="primary"
                onClick={() => {
                  setDraft({
                    base: published.revision,
                    policy: openPolicy(
                      { ...restore.policy, routes: restore.policy.routes ?? {} },
                      data.a_share_provider,
                    ),
                    key: newIdempotencyKey(),
                  });
                  setRestore(null);
                }}
              >
                载入
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
      <Dialog
        open={confirm}
        onOpenChange={(open) => {
          if (!mutation.isPending) setConfirm(open);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={Save}>保存这些修改？</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>保存后新请求使用新设置，已有调用记录保留。</DialogDescription>
            <p className="mt-3 text-sm">
              A 股数据源 · {selected === "tushare" ? "Tushare" : "同花顺 Financial-API"}
            </p>
            {mutation.error && (
              <p role="alert" className="mt-3 text-sm text-danger">
                {mutation.error.message}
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
              disabled={!canPublish}
              onClick={() => {
                if (draft) mutation.mutate(draft);
              }}
            >
              确认保存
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
