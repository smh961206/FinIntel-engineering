import { EmptyState } from "../../components/states";
import { useSaveShortcut } from "../../lib/useSaveShortcut";
import { Switch } from "../../components/ui/switch-track";
import { PanelHeading } from "../../components/PanelHeader";
import { measureDraft } from "../../lib/stickyOffset";
import { Pagination } from "../../components/Pagination";
import { useCursorPagination, usePagination } from "../../lib/usePagination";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  TriangleAlert,
  Activity,
  type LucideIcon,
  ReceiptText,
  ShieldCheck,
  Wallet,
  AudioLines,
  Bot,
  Brain,
  ChartCandlestick,
  CodeXml,
  Database,
  Globe,
  ScanText,
  FileSearch,
  Sparkles,
  ChevronRight,
  Settings2,
  CircleAlert,
  History,
  RefreshCw,
  Save,
  X,
} from "lucide-react";
import { useId, useState } from "react";
import { Link } from "react-router-dom";
import { listCreators } from "../../api/creators";
import { listLive } from "../../api/live";
import {
  loadExternalServices,
  loadPolicyHistory,
  publishExternalPolicy,
  type ExternalServicesState,
  type PolicyVersion,
  type ServicePolicy,
  type ServiceRegistration,
  type ServiceCatalogEntry,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Select } from "../../components/ui/select";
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
import { cn, formatBeijingTime, newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";
import { useTabState } from "../../stores/tabState";
import { invalidRoute } from "./sceneValidation";
import { SceneRoutes } from "./SceneRoutes";
import { ServiceSearch } from "./ServiceControls";
import { ServiceRuntimeConfig } from "./ServiceRuntimeConfig";
import { FinancialCredential } from "./FinancialCredential";
import { DeepSeekCredentialCard } from "./DeepSeekCredentialCard";

const root = ["external-services"] as const;
const capabilityNames: Record<string, string> = {
  asr: "语音识别 ASR",
  chat: "文本大模型",
  ocr: "图文识别 OCR",
  vision: "视觉理解",
  search: "联网搜索",
  fetch: "网页读取",
  financial: "财经数据",
  embedding: "向量模型",
  rerank: "重排序",
};
const providerNames: Record<string, string> = {
  deepseek: "DeepSeek",
  hithink: "同花顺",
  tushare: "Tushare",
  longbridge: "Longbridge",
};
const taskNames: Record<string, string> = {
  "live_segment.asr": "实时语音识别",
  "live_segment.correct": "自动校对",
  "transcript.reading_layout": "语义分段",
};
const pricingNames: Record<string, string> = {
  price_version: "价格版本",
  rate_per_hour: "每小时",
  input_per_million: "百万输入 Token",
  output_per_million: "百万输出 Token",
  currency: "币种",
};
const stateNames: Record<string, string> = {
  reserved: "已预留",
  submitted: "调用中",
  settled: "已结算",
  unknown: "待对账",
  released: "已释放",
};
type Draft = { base: number; policy: ServicePolicy; key: string };

const serviceIcons: Partial<Record<ServiceCatalogEntry["key"], typeof Bot>> = {
  "deepseek.asr": AudioLines,
  "deepseek.flash": Sparkles,
  "deepseek.pro": Brain,
  "deepseek.ocr": ScanText,
  "deepseek.search": FileSearch,
  "deepseek.fetch": Globe,
  "longbridge.financial": ChartCandlestick,
};

function ServiceIcon({ service }: { service: ServiceCatalogEntry }) {
  const Icon = serviceIcons[service.key] ?? Bot;
  return (
    <span className="flex size-4 shrink-0 items-center justify-center text-accent @sm:size-9 @sm:rounded-lg @sm:bg-accent-soft">
      <Icon aria-hidden className="size-4 @sm:size-[18px]" />
    </span>
  );
}

function Panel({
  icon,
  title,
  description,
  children,
}: {
  icon: LucideIcon;
  title: string;
  description?: string | undefined;
  children: React.ReactNode;
}) {
  return (
    <section className="surface-panel overflow-clip">
      <div className="border-b border-border px-4 py-3">
        <PanelHeading as="h3" icon={icon}>
          {title}
        </PanelHeading>
        {description && <p className="mt-1 text-xs text-secondary">{description}</p>}
      </div>
      {children}
    </section>
  );
}

function ServiceRow({
  service,
  policy,
  onChange,
}: {
  service: ServiceRegistration;
  policy: ServicePolicy;
  onChange: (next: ServicePolicy) => void;
}) {
  const enabled = !policy.disabled_provider_ids.includes(service.id);
  const prices = Object.entries(service.pricing).filter(([key]) => pricingNames[key]);
  return (
    <div className="grid gap-3 px-4 py-4 @3xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] @3xl:items-center">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <h4 className="font-medium">{providerNames[service.provider] ?? service.provider}</h4>
          <Badge>{capabilityNames[service.capability] ?? service.capability}</Badge>
          <StatusBadge tone={service.registered_active ? "success" : "warning"}>
            {service.registered_active ? "已接入" : "后台未启用"}
          </StatusBadge>
        </div>
        <p className="mt-1 break-all text-sm text-secondary">{service.model_id}</p>
        <p className="mt-1 break-all text-xs text-muted">
          {service.endpoint ?? "系统自动选择接口"}
        </p>
        <p className="mt-1 text-xs text-muted">
          {service.provider === "deepseek"
            ? "DeepSeek 共享密钥"
            : service.credential_managed
              ? "密钥已由后台保存"
              : "尚未关联密钥"}
        </p>
      </div>
      <div className="space-y-1 text-xs text-secondary">
        {prices.length ? (
          prices.map(([key, value]) => (
            <p key={key} className="break-all">
              <span className="text-muted">{pricingNames[key]} </span>
              {value}
            </p>
          ))
        ) : (
          <p>暂无计费单价</p>
        )}
      </div>
      <div className="flex items-center gap-2">
        <span className="text-xs text-secondary">{enabled ? "允许调用" : "禁止调用"}</span>
        <Switch
          label={`${service.model_id} 允许调用`}
          checked={enabled}
          disabled={!service.registered_active}
          onChange={(value) =>
            onChange({
              ...policy,
              disabled_provider_ids: value
                ? policy.disabled_provider_ids.filter((id) => id !== service.id)
                : [...policy.disabled_provider_ids, service.id],
            })
          }
        />
      </div>
    </div>
  );
}

function ServiceInventory({
  openDetail,
  data,
  policy,
  update,
}: {
  openDetail: (key: ServiceCatalogEntry["key"]) => void;
  data: ExternalServicesState;
  policy: ServicePolicy;
  update: (next: ServicePolicy) => void;
}) {
  const disabled = policy.disabled_service_keys ?? [];
  const ai = usePagination(
    data.catalog.filter((service) => service.category === "ai"),
    "services.ai.page",
    "",
    10,
  );
  const selected = policy.a_share_provider ?? data.a_share_provider;
  const financial = usePagination(
    data.catalog.filter(
      (service) => service.category === "financial" && service.source_selected === null,
    ),
    "services.financial.page",
    "",
    10,
  );
  return (
    <div className="space-y-4">
      {(
        [
          ["ai", "DeepSeek 服务"],
          ["financial", "财经数据服务"],
        ] as const
      ).map(([category, title]) => (
        <Panel
          key={category}
          icon={category === "ai" ? Bot : ChartCandlestick}
          title={title}
          description={
            category === "financial"
              ? "凭据按服务单独保存，配置备用来源不会切换当前来源。"
              : "开关控制任务能否调用该服务。选择服务可查看接口、单价和后台配置。"
          }
        >
          {category === "financial" && (
            <fieldset className="mt-4 min-w-0 border-b border-border px-4 pb-4">
              <legend>
                <PanelHeading as="span" icon={Database} className="text-sm">
                  A 股数据源（必选其一）
                </PanelHeading>
              </legend>
              <p className="mt-1 text-xs text-secondary">
                行情、指数、财报和公告共用一个来源。保存后生效，缺失或失败时不会自动切换。
              </p>
              <div className="mt-3 grid gap-3 @xl:grid-cols-2">
                {(["hithink", "tushare"] as const).map((source) => {
                  const service = data.catalog.find((entry) => entry.provider === source);
                  if (!service) return null;
                  return (
                    <div
                      key={source}
                      className={`flex flex-col justify-between rounded-lg border px-3 transition-colors focus-within:ring-2 focus-within:ring-accent/40 ${selected === source ? "border-accent bg-accent/5" : "border-border hover:border-accent/50"}`}
                    >
                      <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-3 py-3">
                        <input
                          type="radio"
                          name="a-share-provider"
                          value={source}
                          aria-label={service.name}
                          className="size-4 shrink-0 accent-accent"
                          checked={selected === source}
                          onChange={() =>
                            update({
                              ...policy,
                              a_share_provider: source,
                              disabled_service_keys: disabled.filter(
                                (key) => key !== "hithink.financial" && key !== "tushare.financial",
                              ),
                            })
                          }
                        />
                        <span className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-medium">
                          {service.name}
                          {source === data.a_share_provider && <Badge>当前 A 股来源</Badge>}
                          {source === selected && source !== data.a_share_provider && (
                            <StatusBadge tone="warning">待保存</StatusBadge>
                          )}
                          <span className="w-full text-xs text-secondary">
                            {disabled.includes(service.key)
                              ? "已禁止调用"
                              : service.registered_active
                                ? "已接入"
                                : "待接入"}
                          </span>
                        </span>
                      </label>
                      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border py-2.5">
                        <FinancialCredential service={service} />
                        <Button
                          size="compact"
                          variant="ghost"
                          aria-label={service.name + " 详情"}
                          onClick={() => openDetail(service.key)}
                        >
                          详情
                          <ChevronRight aria-hidden />
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </fieldset>
          )}
          <div className="divide-y divide-border">
            {(category === "ai" ? ai.items : financial.items).map((service) => (
              <div
                key={service.key}
                className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-2 px-4 py-3 transition-colors interactive-row @3xl:grid-cols-[minmax(0,1fr)_auto_8rem]"
              >
                <button
                  type="button"
                  className="group flex min-w-0 items-center gap-2 text-left @sm:gap-3"
                  aria-label={service.name + " 详情"}
                  onClick={() => openDetail(service.key)}
                >
                  <ServiceIcon service={service} />
                  <span className="min-w-0">
                    <span className="flex flex-wrap items-center gap-1 text-sm font-medium group-hover:text-accent">
                      {service.name}
                      <ChevronRight aria-hidden className="size-4 text-muted" />
                    </span>
                    <span className="mt-0.5 block text-xs leading-5 text-secondary">
                      {service.purpose}
                    </span>
                  </span>
                </button>
                <div className="col-span-full col-start-1 row-start-2 flex flex-wrap items-center gap-2 @sm:pl-12 @3xl:col-auto @3xl:row-auto @3xl:pl-0">
                  <StatusBadge tone={service.registered_active ? "success" : "neutral"}>
                    {service.registered_active
                      ? "已接入"
                      : service.registration_ids.length
                        ? "后台未启用"
                        : "待接入"}
                  </StatusBadge>
                  {category === "financial" && <FinancialCredential service={service} />}
                </div>
                <div className="col-start-2 row-start-1 flex justify-end items-center gap-2 @3xl:col-auto @3xl:row-auto">
                  <span className="hidden text-xs text-secondary @md:inline">
                    {disabled.includes(service.key) ? "禁止调用" : "允许调用"}
                  </span>
                  <Switch
                    label={`${service.name} 允许调用`}
                    checked={!disabled.includes(service.key)}
                    onChange={(value) =>
                      update({
                        ...policy,
                        disabled_service_keys: value
                          ? disabled.filter((key) => key !== service.key)
                          : [...disabled, service.key],
                      })
                    }
                  />
                </div>
              </div>
            ))}
          </div>
          <Pagination sticky {...(category === "ai" ? ai.controls : financial.controls)} />
        </Panel>
      ))}
    </div>
  );
}

function AdvancedSettings({
  data,
  policy,
  update,
  openDetail,
  openHistory,
}: {
  data: ExternalServicesState;
  policy: ServicePolicy;
  update: (policy: ServicePolicy) => void;
  openDetail: (key: ServiceCatalogEntry["key"]) => void;
  openHistory: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const contentId = useId();
  const unmatched = data.providers.filter(
    (provider) => !data.catalog.some((item) => item.registration_ids.includes(provider.id)),
  );
  const other = usePagination(unmatched, "services.other.page", "", 10);
  return (
    <section className="surface-panel overflow-clip">
      <h3>
        <button
          type="button"
          aria-expanded={expanded}
          aria-controls={contentId}
          aria-label="更多设置"
          onClick={() => setExpanded((value) => !value)}
          className="flex w-full items-center gap-3 px-4 py-4 text-left transition-colors interactive-row focus-visible:outline-offset-[-2px]"
        >
          <Settings2 aria-hidden className="size-4 shrink-0 text-accent" />
          <span className="min-w-0 flex-1">
            <span className="block text-sm font-semibold">更多设置</span>
            <span className="mt-1 block text-xs font-normal text-secondary">
              调用范围、模型、服务明细和历史版本
            </span>
          </span>
          <span className="text-xs font-normal text-secondary">{expanded ? "收起" : "展开"}</span>
          <ChevronRight
            aria-hidden
            className={cn(
              "size-4 shrink-0 text-secondary transition-transform motion-reduce:transition-none",
              expanded && "rotate-90",
            )}
          />
        </button>
      </h3>
      <div id={contentId} hidden={!expanded} className="border-t border-border">
        {expanded && (
          <div className="space-y-4 bg-surface-muted/40 p-3 sm:p-4">
            <div className="flex flex-wrap items-center gap-2">
              <SceneRoutes data={data} policy={policy} update={update} />
              <Button onClick={openHistory}>
                <History aria-hidden />
                版本历史
              </Button>
            </div>
            <ScopeEditor policy={policy} update={update} />
            <ServiceInventory data={data} policy={policy} update={update} openDetail={openDetail} />
            {unmatched.length > 0 && (
              <Panel icon={Settings2} title="其他服务配置">
                <div className="divide-y divide-border">
                  {other.items.map((service) => (
                    <ServiceRow
                      key={service.id}
                      service={service}
                      policy={policy}
                      onChange={update}
                    />
                  ))}
                </div>
                <Pagination sticky {...other.controls} />
              </Panel>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function ServiceDetail({
  service,
  data,
  policy,
  update,
}: {
  service: ServiceCatalogEntry;
  data: ExternalServicesState;
  policy: ServicePolicy;
  update: (next: ServicePolicy) => void;
}) {
  const registrations = data.providers.filter((row) => service.registration_ids.includes(row.id));
  const registrationPage = usePagination(
    registrations,
    "services.registrations.page",
    service.key,
    10,
  );
  return (
    <>
      <DialogHeader>
        <DialogTitle icon={serviceIcons[service.key] ?? Bot}>{service.name}</DialogTitle>
      </DialogHeader>
      <DialogBody>
        <DialogDescription>{service.purpose}</DialogDescription>
        <details className="rounded-lg border border-border px-3 text-sm">
          <summary className="cursor-pointer py-3 font-medium">
            <PanelHeading as="span" icon={CodeXml} className="inline-flex align-middle">
              技术信息 · 接口地址和服务标识
            </PanelHeading>
          </summary>
          <dl className="mb-3 grid grid-cols-[4.5rem_minmax(0,1fr)] gap-x-3 gap-y-2 rounded-lg bg-surface-muted/60 p-3 text-sm sm:grid-cols-[6rem_minmax(0,1fr)] sm:p-4 [&_dd]:break-words">
            <dt className="text-secondary">接口地址</dt>
            <dd className="break-all">{service.endpoint}</dd>
            <dt className="text-secondary">凭据类型</dt>
            <dd>
              {service.credential_fields.join("、")}
              {service.provider === "deepseek" && " · DeepSeek 共享密钥"}
            </dd>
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
            {service.qualification && (
              <>
                <dt className="text-secondary">使用约束</dt>
                <dd>{service.qualification}</dd>
              </>
            )}
          </dl>
        </details>
        {(service.key === "deepseek.asr" ||
          service.key === "deepseek.flash" ||
          service.key === "deepseek.pro") && (
          <div className="mb-4">
            <ServiceRuntimeConfig serviceKey={service.key} />
          </div>
        )}
        <Panel
          icon={ReceiptText}
          title="后台接入与计费"
          description="已接入表示系统已配置连接方式。实际使用还需要有效密钥、调用权限和足够的预算。"
        >
          {registrations.length ? (
            <div className="divide-y divide-border">
              {registrationPage.items.map((row) => (
                <ServiceRow key={row.id} service={row} policy={policy} onChange={update} />
              ))}
            </div>
          ) : (
            <p className="p-4 text-sm text-secondary">该服务尚未接入，保存设置后也不会发起调用。</p>
          )}
          <Pagination {...registrationPage.controls} />
        </Panel>
      </DialogBody>
      <DialogFooter>
        <span className="mr-auto text-xs text-secondary">
          价格单独发布。修改开关后，请返回外部服务页保存。
        </span>
        <DialogClose asChild>
          <Button>完成</Button>
        </DialogClose>
      </DialogFooter>
    </>
  );
}

function ScopeEditor({
  policy,
  update,
}: {
  policy: ServicePolicy;
  update: (next: ServicePolicy) => void;
}) {
  const [scopeId, setScopeId] = useState("");
  const creators = useInfiniteQuery({
    queryKey: ["external-services", "creators"],
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) => listCreators(pageParam, signal, undefined, 25),
    getNextPageParam: (page) => page.next_cursor,
    enabled: policy.scope === "creators",
  });
  const sessions = useInfiniteQuery({
    queryKey: ["external-services", "sessions"],
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) => listLive(pageParam, signal, { limit: 25 }),
    getNextPageParam: (page) => page.next_cursor,
    enabled: policy.scope === "sessions",
  });
  const scopeQuery = policy.scope === "creators" ? creators : sessions;
  const scopePage = useCursorPagination("services.scope.options.page", policy.scope, scopeQuery);
  const scopeOptions =
    policy.scope === "creators"
      ? (creators.data?.pages.flatMap((page) => page.items) ?? []).map(({ id, name }) => ({
          id,
          name,
        }))
      : (sessions.data?.pages.flatMap((page) => page.items) ?? []).map((item) => ({
          id: item.id,
          name: `${item.creator_name} · ${item.title ?? item.platform} · ${item.id.slice(0, 8)}`,
        }));
  const visibleOptions = new Set(scopeQuery.data?.pages[scopePage.page]?.items.map(({ id }) => id));
  const selectedPage = usePagination(
    policy.scope_ids,
    "services.policy.scope.page",
    policy.scope,
    10,
  );
  const addScope = (id: string) => {
    const value = id.trim().toLowerCase();
    if (
      !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value) ||
      policy.scope_ids.includes(value) ||
      policy.scope_ids.length >= 100
    )
      return;
    update({ ...policy, scope_ids: [...policy.scope_ids, value] });
    setScopeId("");
  };
  return (
    <div className="surface-panel space-y-3 px-4 py-4">
      <label className="flex flex-wrap items-center justify-between gap-2 text-sm font-medium">
        <PanelHeading as="span" icon={ShieldCheck}>
          调用范围
        </PanelHeading>
        <Select
          value={policy.scope}
          onChange={(event) =>
            update({
              ...policy,
              scope: event.target.value as ServicePolicy["scope"],
              scope_ids: [],
            })
          }
        >
          <option value="authorized">所有已授权的博主和场次</option>
          <option value="creators">仅指定博主</option>
          <option value="sessions">仅指定场次</option>
        </Select>
      </label>
      {policy.scope !== "authorized" && (
        <div className="space-y-2 [&>span]:max-w-full">
          <Select
            aria-label={policy.scope === "creators" ? "选择博主" : "选择直播场次"}
            value=""
            onChange={(e) => addScope(e.target.value)}
            className="w-full max-w-full"
          >
            <option value="">选择{policy.scope === "creators" ? "博主" : "场次"}</option>
            {scopeOptions
              .filter((item) => visibleOptions.has(item.id) && !policy.scope_ids.includes(item.id))
              .map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
          </Select>
          {policy.scope_ids.length === 0 && (
            <p role="status" className="text-xs text-warning">
              尚未选择{policy.scope === "creators" ? "博主" : "场次"}
              。保存后所有新付费调用都会等待。
            </p>
          )}
          <Pagination {...scopePage.controls} />
          {scopeQuery.isPending && <InlineLoading label="读取可选范围" />}
          {scopeQuery.isError && !scopeQuery.isFetchNextPageError && (
            <ReadFailure
              name="调用范围"
              retry={() => {
                void scopeQuery.refetch();
              }}
            />
          )}
          <details>
            <summary className="cursor-pointer py-1 text-xs text-secondary">按编号添加</summary>
            <div className="flex gap-2">
              <Input
                aria-label="范围完整编号"
                placeholder="粘贴完整 UUID"
                value={scopeId}
                onChange={(e) => setScopeId(e.target.value)}
              />
              <Button
                disabled={
                  !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
                    scopeId.trim(),
                  ) || policy.scope_ids.includes(scopeId.trim())
                }
                onClick={() => addScope(scopeId)}
              >
                添加
              </Button>
            </div>
          </details>
          <div className="flex flex-wrap gap-1">
            {selectedPage.items.map((id) => (
              <span
                key={id}
                className="inline-flex max-w-full items-center gap-1 rounded border border-border px-2 py-1 text-xs text-secondary"
              >
                <span className="truncate" title={id}>
                  {scopeOptions.find((item) => item.id === id)?.name ?? id}
                </span>
                <Button
                  size="iconCompact"
                  variant="ghost"
                  className="size-5"
                  aria-label={`移除 ${id}`}
                  onClick={() =>
                    update({
                      ...policy,
                      scope_ids: policy.scope_ids.filter((item) => item !== id),
                    })
                  }
                >
                  <X aria-hidden />
                </Button>
              </span>
            ))}
          </div>
          <Pagination {...selectedPage.controls} />
        </div>
      )}
    </div>
  );
}

function UsagePanel({
  data,
  refresh,
  refreshing,
}: {
  data: ExternalServicesState;
  refresh: () => void;
  refreshing: boolean;
}) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const rows = data.recent_usage.filter(
    (item) =>
      (!status || item.state === status) &&
      [
        item.model_id,
        item.provider,
        providerNames[item.provider],
        item.creator_name,
        item.task_kind,
        item.task_kind && taskNames[item.task_kind],
      ]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  const pagination = usePagination(
    rows,
    "services.usage.page",
    JSON.stringify([query, status]),
    10,
  );
  return (
    <>
      <DialogHeader>
        <DialogTitle icon={Activity}>调用记录</DialogTitle>
        <div className="mt-3 grid min-w-0 gap-2 @xl:flex @xl:items-center [&_select]:min-w-0 [&_select]:w-full">
          <ServiceSearch
            label="搜索调用记录"
            placeholder="搜索服务、任务或博主"
            value={query}
            onChange={setQuery}
          />
          <div className="flex items-center gap-2 [&>span]:min-w-0 [&>span]:flex-1">
            <Select
              aria-label="结算状态"
              value={status}
              onChange={(e) => setStatus(e.target.value)}
            >
              <option value="">全部状态</option>
              {Object.entries(stateNames).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </Select>
            <Button loading={refreshing} onClick={refresh}>
              <RefreshCw aria-hidden />
              刷新记录
            </Button>
          </div>
        </div>
      </DialogHeader>
      <DialogBody className="pt-0">
        <DialogDescription className="pt-4">
          显示最近 50
          笔真实服务记录。预留是调用前暂时占用的预算，入账是系统根据用量记录的费用，可能包含估算。待对账表示费用尚未确认。
        </DialogDescription>
        <div className="overflow-clip rounded-lg border border-border">
          {rows.length ? (
            <div className="[overflow-wrap:anywhere]">
              <table aria-label="调用记录" className="data-table w-full text-left @max-2xl:block">
                <thead className="column-heading bg-surface-muted text-xs text-secondary @max-2xl:sr-only">
                  <tr>
                    <th className="px-3 py-3">服务 / 任务</th>
                    <th className="px-3 py-3">状态</th>
                    <th className="px-3 py-3">预留</th>
                    <th className="px-3 py-3">入账金额</th>
                    <th className="px-3 py-3">时间</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border @max-2xl:block [&_tr:hover]:bg-surface-muted/40">
                  {pagination.items.map((item) => (
                    <tr
                      key={item.reservation_id}
                      className="@max-2xl:grid @max-2xl:grid-cols-2 @max-2xl:px-3 @max-2xl:py-2"
                    >
                      <td className="px-3 py-2 @max-2xl:col-span-2 @max-2xl:px-0">
                        <p className="font-medium">
                          {providerNames[item.provider] ?? item.provider} · {item.model_id}
                        </p>
                        <p className="mt-1 text-muted">
                          {[
                            item.creator_name,
                            item.task_kind ? (taskNames[item.task_kind] ?? item.task_kind) : null,
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </p>
                      </td>
                      <td className="px-3 py-2 @max-2xl:px-0">
                        <StatusBadge
                          tone={
                            item.state === "settled"
                              ? "success"
                              : item.state === "unknown"
                                ? "warning"
                                : "neutral"
                          }
                        >
                          {stateNames[item.state] ?? item.state}
                        </StatusBadge>
                      </td>
                      <td className="px-3 py-2 tabular-nums @max-2xl:px-0">
                        <span className="text-muted @2xl:hidden">预留 </span>
                        {item.estimated_amount} {item.currency}
                      </td>
                      <td className="px-3 py-2 tabular-nums @max-2xl:px-0">
                        <span className="text-muted @2xl:hidden">入账 </span>
                        {item.actual_amount ?? "—"} {item.currency}
                      </td>
                      <td className="px-3 py-2 text-muted @max-2xl:px-0">
                        {formatBeijingTime(item.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              compact
              title={data.recent_usage.length ? "没有匹配的调用记录" : "暂无真实外部服务费用记录。"}
              action={
                query || status ? (
                  <Button
                    size="compact"
                    onClick={() => {
                      setQuery("");
                      setStatus("");
                    }}
                  >
                    清除筛选
                  </Button>
                ) : null
              }
            />
          )}
        </div>
      </DialogBody>
      <DialogFooter className="justify-between [&_nav]:border-0 [&_nav]:p-0">
        <span className="text-xs text-secondary" role="status">
          共 {rows.length} 笔
        </span>
        <Pagination {...pagination.controls} />
      </DialogFooter>
    </>
  );
}

function policySignature(policy: ServicePolicy, source: ExternalServicesState["a_share_provider"]) {
  return JSON.stringify({
    source: policy.a_share_provider ?? source,
    paused: policy.paused,
    scope: policy.scope,
    ids: [...policy.scope_ids].sort(),
    providers: [...policy.disabled_provider_ids].sort(),
    services: [...(policy.disabled_service_keys ?? [])].sort(),
    day: policy.daily_limit,
    month: policy.monthly_limit,
    routes: Object.entries(policy.routes ?? {}).sort(([a], [b]) => a.localeCompare(b)),
  });
}

function limitUnits(amount: string) {
  const [whole, decimal = ""] = amount.split(".");
  return BigInt((whole ?? "0") + decimal.padEnd(8, "0"));
}

function scopeLabel(policy: ServicePolicy) {
  if (policy.scope === "authorized") return "所有已授权的博主和场次";
  if (!policy.scope_ids.length) return "名单为空，所有新付费调用都会等待";
  return `仅限 ${policy.scope_ids.length} 个${policy.scope === "creators" ? "博主" : "场次"}`;
}

function Limits({
  policy,
  data,
  update,
}: {
  policy: ServicePolicy;
  data: ExternalServicesState;
  update: (next: ServicePolicy) => void;
}) {
  const { budget, published } = data;
  return (
    <div className="grid gap-4 @lg:grid-cols-2">
      {(
        [
          [
            "daily_limit",
            "每日",
            "今日",
            budget.day_spent,
            budget.day_reserved,
            budget.day_available,
          ],
          [
            "monthly_limit",
            "每月",
            "本月",
            budget.month_spent,
            budget.month_reserved,
            budget.month_available,
          ],
        ] as const
      ).map(([key, period, scope, spent, reserved, available]) => {
        const active = published.policy[key];
        const changed = active !== policy[key];
        const empty = active == null || Number(active) === 0;
        const exhausted = empty || (available !== undefined && Number(available) <= 0);
        const ratio =
          empty || available === undefined
            ? 0
            : Math.max(0, Math.min(100, (1 - Number(available) / Number(active)) * 100));
        return (
          <div key={key} className="min-w-0 space-y-3 rounded-lg border border-border p-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-secondary">
              <span>{scope}可用</span>
              <span>{active == null ? "尚未设置" : "生效上限 ¥" + active}</span>
            </div>
            <div className="break-all text-xl font-semibold tabular-nums">
              {empty
                ? "¥0.00"
                : available === undefined
                  ? "待更新"
                  : "¥" + available.replace(/(\.\d{2}\d*?)0+$/, "$1")}
            </div>
            <div aria-hidden className="h-1.5 overflow-hidden rounded-full bg-surface-muted">
              <div
                className="h-full rounded-full bg-accent"
                style={{ width: String(ratio) + "%" }}
              />
            </div>
            <div className="flex flex-wrap justify-between gap-1 text-xs text-secondary tabular-nums">
              <span>已用 ¥{spent}</span>
              <span>调用中已预留 ¥{reserved}</span>
            </div>
            <label className="grid gap-1.5 text-sm font-medium">
              <span>
                {period}上限（元） {changed && <span className="text-xs text-warning">未保存</span>}
              </span>
              <Input
                aria-label={period + "上限（元）"}
                inputMode="decimal"
                placeholder="未设置时暂停付费"
                value={policy[key] ?? ""}
                onChange={(e) => update({ ...policy, [key]: e.target.value || null })}
              />
            </label>
            {exhausted && (
              <p className="text-xs text-warning">{scope}暂无可用预算，新的付费请求等待。</p>
            )}
          </div>
        );
      })}
    </div>
  );
}

function PolicyChanges({ data, policy }: { data: ExternalServicesState; policy: ServicePolicy }) {
  const previous = data.published.policy;
  const source = policy.a_share_provider ?? data.a_share_provider;
  const serviceKeys = new Set([
    ...(previous.disabled_service_keys ?? []),
    ...(policy.disabled_service_keys ?? []),
  ]);
  const ids = new Set([...previous.disabled_provider_ids, ...policy.disabled_provider_ids]);
  const codes = new Set([
    ...Object.keys(previous.routes ?? {}),
    ...Object.keys(policy.routes ?? {}),
  ]);
  const changedScope =
    previous.scope !== policy.scope ||
    previous.scope_ids.length !== policy.scope_ids.length ||
    policy.scope_ids.some((id) => !previous.scope_ids.includes(id));
  return (
    <div className="mt-3 space-y-2 text-sm wrap-anywhere">
      {previous.paused !== policy.paused && (
        <p>{policy.paused ? "暂停新付费调用，直播照常录制。" : "允许已授权的任务发起付费调用。"}</p>
      )}
      {previous.daily_limit !== policy.daily_limit && (
        <p>
          每日上限 · {policy.daily_limit === null ? "未设置，暂停付费" : "¥" + policy.daily_limit}
        </p>
      )}
      {previous.monthly_limit !== policy.monthly_limit && (
        <p>
          每月上限 ·{" "}
          {policy.monthly_limit === null ? "未设置，暂停付费" : "¥" + policy.monthly_limit}
        </p>
      )}
      {changedScope && <p>调用范围 · {scopeLabel(policy)}</p>}
      {source !== data.a_share_provider && <p>A 股数据源 · {providerNames[source]}</p>}
      {[...serviceKeys].map((key) => {
        const disabled = !!policy.disabled_service_keys?.includes(key);
        if (disabled === !!previous.disabled_service_keys?.includes(key)) return null;
        const name = data.catalog.find((service) => service.key === key)?.name ?? key;
        return (
          <p key={key} className={disabled ? "text-warning" : ""}>
            {disabled
              ? `禁止 ${name}，依赖它的新任务会等待。`
              : key === "hithink.financial" || key === "tushare.financial"
                ? `解除 ${name} 的旧限制，仅选中的 A 股来源可用。`
                : `解除 ${name} 的调用限制`}
          </p>
        );
      })}
      {[...ids].map((id) => {
        const disabled = policy.disabled_provider_ids.includes(id);
        if (disabled === previous.disabled_provider_ids.includes(id)) return null;
        return (
          <p key={id}>
            {data.providers.find((item) => item.id === id)?.model_id ?? id} ·{" "}
            {disabled ? "禁止调用" : "解除调用限制"}
          </p>
        );
      })}
      {[...codes].map((code) => {
        const route = policy.routes?.[code];
        if (JSON.stringify(route) === JSON.stringify(previous.routes?.[code])) return null;
        const name = data.scenes?.find((scene) => scene.code === code)?.name ?? code;
        return (
          <p key={code}>
            {name} ·{" "}
            {route ? (
              <>
                {route.model === "pro" ? "Pro" : "Flash"}
                {route.upgrade_chars > 0 && ` → Pro（${route.upgrade_chars} 字符）`} · 思考
                {route.thinking ? "开启" : "关闭"} · {route.max_tokens} Token ·{" "}
                {route.timeout_seconds} 秒
              </>
            ) : (
              "恢复默认设置"
            )}
          </p>
        );
      })}
    </div>
  );
}

function PolicyWorkspace({
  data,
  refresh,
  refreshing,
}: {
  data: ExternalServicesState;
  refresh: () => void;
  refreshing: boolean;
}) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const saveButton = useSaveShortcut();
  const [draft, setDraft] = useTabState<Draft | null>("external-service-policy-draft", null);
  const [usageOpen, setUsageOpen] = useState(false);
  const [detailKey, setDetailKey] = useState<ServiceCatalogEntry["key"] | null>(null);
  const detail = data.catalog.find((item) => item.key === detailKey);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [discard, setDiscard] = useState(false);
  const [restore, setRestore] = useState<PolicyVersion | null>(null);
  const [notice, setNotice] = useState("");
  const published = data.published;
  const policy = draft?.policy ?? published.policy;
  const stale = draft !== null && draft.base !== published.revision;
  const moneyOk = (value: string | null) => value === null || /^\d{1,16}(\.\d{1,8})?$/.test(value);
  const invalidScene = Object.entries(policy.routes ?? {}).find(([, r]) => invalidRoute(r));
  const invalidLimits =
    policy.daily_limit &&
    policy.monthly_limit &&
    moneyOk(policy.daily_limit) &&
    moneyOk(policy.monthly_limit) &&
    limitUnits(policy.daily_limit) > limitUnits(policy.monthly_limit);
  const canPublish =
    !!draft &&
    !invalidScene &&
    !invalidLimits &&
    !stale &&
    moneyOk(policy.daily_limit) &&
    moneyOk(policy.monthly_limit);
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
      publishExternalPolicy(value.base, value.policy, csrfToken, value.key),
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
    setDraft(
      !stale &&
        policySignature(next, data.a_share_provider) ===
          policySignature(published.policy, data.a_share_provider)
        ? null
        : {
            base: draft ? draft.base : published.revision,
            policy: next,
            key: newIdempotencyKey(),
          },
    );
    mutation.reset();
    setNotice("");
  };
  return (
    <div className="@container space-y-4">
      <section aria-label="自动调用" className="surface-panel divide-y divide-border px-4">
        <div className="py-4">
          <div className="flex items-center justify-between gap-3">
            <PanelHeading icon={ShieldCheck} className="text-sm">
              允许付费调用
            </PanelHeading>
            <div className="flex items-center gap-2">
              {published.policy.paused !== policy.paused && (
                <span className="text-xs text-warning">
                  {policy.paused ? "保存后暂停" : "保存后允许"}
                </span>
              )}
              <Switch
                label="允许付费调用"
                checked={!policy.paused}
                onChange={(allowed) => update({ ...policy, paused: !allowed })}
              />
            </div>
          </div>
          <p className="mt-1 text-xs leading-5 text-secondary">
            仅限已授权任务。关闭后新付费任务等待，录制继续。
          </p>
          <p className="mt-1 text-xs leading-5 text-secondary">
            转写和校对在「直播自动处理」中设置，也可在
            <Link
              className="mx-1 font-medium whitespace-nowrap text-accent hover:underline"
              to="/creators"
            >
              博主管理
            </Link>
            单独调整。
          </p>
          {!data.catalog.some((service) => service.registered_active) &&
            !data.providers.some((provider) => provider.registered_active) && (
              <p className="mt-2 text-xs text-warning">
                暂无已接入的外部服务，打开开关也不会发起调用。
              </p>
            )}
          {policy.scope !== "authorized" && (
            <p className="mt-2 text-xs text-warning">
              {scopeLabel(policy)}。可在「更多设置」调整。
            </p>
          )}
          {(!!policy.disabled_service_keys?.length || !!policy.disabled_provider_ids.length) && (
            <p className="mt-2 text-xs leading-5 wrap-anywhere text-warning">
              已限制{" "}
              {[
                ...(policy.disabled_service_keys ?? []).map(
                  (key) => data.catalog.find((item) => item.key === key)?.name ?? key,
                ),
                ...policy.disabled_provider_ids.map(
                  (id) => data.providers.find((item) => item.id === id)?.model_id ?? "后台配置",
                ),
              ].join("、")}
              。可在「更多设置」调整。
            </p>
          )}
        </div>
        <DeepSeekCredentialCard />
      </section>
      <section className="surface-panel space-y-3 px-4 py-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <PanelHeading icon={Wallet} className="text-sm">
            系统总预算
          </PanelHeading>
          <Button size="compact" onClick={() => setUsageOpen(true)}>
            <Activity aria-hidden />
            调用记录
          </Button>
        </div>
        <p className="text-sm text-secondary">
          所有博主和付费任务共享。保存后立即用于新请求，任一额度不足时暂停付费，录制继续。
        </p>
        <Limits policy={policy} data={data} update={update} />
        <div className="flex flex-wrap justify-between gap-2 text-xs leading-5 text-secondary">
          <span>按北京时间统计，含模拟任务。留空或填 0 将暂停付费。已发出的请求照常结算。</span>
          <Link className="text-accent hover:underline" to="/settings/live-ai">
            设置每位博主的直播预算 →
          </Link>
        </div>
      </section>
      {notice && (
        <p role="status" className="feedback-success">
          {notice}
        </p>
      )}
      <AdvancedSettings
        data={data}
        policy={policy}
        update={update}
        openDetail={setDetailKey}
        openHistory={() => setHistoryOpen(true)}
      />
      {draft && (
        <section
          ref={measureDraft}
          aria-label="设置修改"
          className="draft-actions rounded-lg border border-accent/40 bg-surface px-3 py-3 sm:px-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone="warning">有未保存的修改</StatusBadge>
              <span className="text-xs text-secondary @max-lg:hidden">密钥与单价单独保存</span>
            </div>
            <div className="flex items-center gap-2 @max-sm:grid @max-sm:w-full @max-sm:grid-cols-2 @max-sm:[&_button]:px-1">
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
          <div className="app-scrollbar max-h-[18dvh] overflow-y-auto overscroll-contain empty:hidden">
            {invalidLimits && (
              <p role="alert" className="mt-2 text-sm text-danger">
                每日花费上限不能超过每月花费上限。
              </p>
            )}
            {stale && (
              <p role="alert" className="mt-3 text-sm text-warning">
                设置已在其他页面更新，请放弃修改后重新编辑。
              </p>
            )}
            {invalidScene && (
              <p role="alert" className="text-sm text-danger">
                {invalidScene[0]} 的模型参数或升级条件无效，请在「更多设置」的「模型设置」中修正。
              </p>
            )}
            {!moneyOk(policy.daily_limit) && (
              <p role="alert" className="mt-3 text-sm text-danger">
                每日上限须为非负金额，最多 8 位小数。
              </p>
            )}
            {!moneyOk(policy.monthly_limit) && (
              <p role="alert" className="mt-3 text-sm text-danger">
                每月上限须为非负金额，最多 8 位小数。
              </p>
            )}
            {mutation.error && !confirm && (
              <p role="alert" className="mt-2 text-sm text-danger">
                {mutation.error.message}
              </p>
            )}
          </div>
        </section>
      )}
      <Dialog
        open={!!detail}
        onOpenChange={(open) => {
          if (!open) setDetailKey(null);
        }}
      >
        {detail && (
          <DialogContent variant="detail" className="@container">
            <ServiceDetail service={detail} data={data} policy={policy} update={update} />
          </DialogContent>
        )}
      </Dialog>
      <Dialog open={usageOpen} onOpenChange={setUsageOpen}>
        <DialogContent variant="detail" className="@container">
          <UsagePanel data={data} refresh={refresh} refreshing={refreshing} />
        </DialogContent>
      </Dialog>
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
                      {version.published_at ? formatBeijingTime(version.published_at) : "初始设置"}{" "}
                      · {version.policy.paused ? "暂停" : "允许调用"}
                    </p>
                    <p className="mt-1 text-xs text-secondary">
                      {version.policy.a_share_provider
                        ? providerNames[version.policy.a_share_provider]
                        : "沿用当前来源"}{" "}
                      · 自定义场景 {Object.keys(version.policy.routes ?? {}).length} 项 · 限制服务{" "}
                      {version.policy.disabled_service_keys?.length ?? 0} 项
                    </p>
                  </div>
                  <Button
                    size="compact"
                    onClick={() => {
                      setHistoryOpen(false);
                      if (draft) setRestore(version);
                      else update({ ...version.policy, routes: version.policy.routes ?? {} });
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
                    policy: { ...restore.policy, routes: restore.policy.routes ?? {} },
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
            <DialogDescription>
              保存后新请求使用新设置，已用和调用中已预留的金额不清零。
            </DialogDescription>
            <PolicyChanges data={data} policy={policy} />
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
  const query = useQuery({
    queryKey: root,
    queryFn: ({ signal }) => loadExternalServices(signal),
    refetchInterval: 30000,
  });
  if (query.isPending) return <PanelLoading label="读取外部服务" />;
  if (!query.data)
    return (
      <section className="surface-panel p-4">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold">
          <CircleAlert aria-hidden className="size-5 text-warning" />
          外部服务管理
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
  return (
    <PolicyWorkspace
      data={query.data}
      refresh={() => {
        void query.refetch();
      }}
      refreshing={query.isFetching}
    />
  );
}
