import { PanelHeading } from "../../components/PanelHeader";
import { measureDraft } from "../../lib/stickyOffset";
import { Pagination } from "../../components/Pagination";
import { useCursorPagination, usePagination } from "../../lib/usePagination";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  TriangleAlert,
  Send,
  Activity,
  type LucideIcon,
  ReceiptText,
  ShieldCheck,
  Wallet,
  AudioLines,
  Bot,
  Brain,
  ChartCandlestick,
  CircleHelp,
  CodeXml,
  Database,
  Globe,
  ScanText,
  FileSearch,
  Sparkles,
  ChevronRight,
  Settings2,
  ListChecks,
  CircleAlert,
  History,
  Plug,
  RefreshCw,
  Save,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { useId, useState } from "react";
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
      <div className="border-b border-border px-4 py-3 sm:px-5">
        <PanelHeading as="h3" icon={icon}>
          {title}
        </PanelHeading>
        {description && <p className="mt-1 text-xs text-secondary">{description}</p>}
      </div>
      {children}
    </section>
  );
}

function Switch({
  label,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (value: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-label={label}
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cn(
        "relative h-5 w-9 shrink-0 rounded-full p-0.5 transition-colors focus-visible:ring-2 focus-visible:ring-accent disabled:opacity-50",
        checked ? "bg-accent" : "bg-muted/50",
      )}
    >
      <span
        aria-hidden
        className={cn(
          "block size-4 rounded-full bg-white shadow-sm transition-transform",
          checked && "translate-x-4",
        )}
      />
    </button>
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
    <div className="grid gap-3 px-4 py-4 @3xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] @3xl:items-center sm:px-5">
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
  data,
  policy,
  update,
}: {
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
              : "打开开关只表示允许任务使用该服务，不会立即发起请求或扣费。标为“待接入”的服务暂时无法使用。"
          }
        >
          {category === "ai" && <DeepSeekCredentialCard />}
          {category === "financial" && (
            <fieldset className="mt-4 min-w-0 border-b border-border px-4 pb-4 sm:px-5">
              <legend>
                <PanelHeading as="span" icon={Database} className="text-sm">
                  A 股数据源（必选其一）
                </PanelHeading>
              </legend>
              <p className="mt-1 text-xs text-secondary">
                行情、指数、财报和公告共用一个来源。发布策略后保存，缺失或失败时不会自动切换。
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
                            <StatusBadge tone="warning">待发布</StatusBadge>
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
                className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-2 px-4 py-3 transition-colors hover:bg-surface-muted/50 sm:px-5 @3xl:grid-cols-[minmax(0,1fr)_auto_8rem]"
              >
                <div className="flex min-w-0 items-center gap-2 @sm:gap-3">
                  <ServiceIcon service={service} />
                  <span className="min-w-0">
                    <span className="flex flex-wrap items-center gap-1 text-sm font-medium">
                      {service.name}
                    </span>
                    <span className="mt-0.5 block text-xs leading-5 text-secondary">
                      {service.purpose}
                    </span>
                  </span>
                </div>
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
  const [selected, setSelected] = useState("");
  const service = data.catalog.find((item) => item.key === selected) ?? data.catalog[0];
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
          aria-label="高级设置"
          onClick={() => setExpanded((value) => !value)}
          className="flex w-full items-center gap-3 px-4 py-4 text-left transition-colors hover:bg-surface-muted/50 focus-visible:outline-offset-[-2px] sm:px-5"
        >
          <Settings2 aria-hidden className="size-4 shrink-0 text-accent" />
          <span className="min-w-0 flex-1">
            <span className="block text-sm font-semibold">高级设置</span>
            <span className="mt-1 block text-xs font-normal text-secondary">
              接口与单价、音频处理、模型参数、评测和版本历史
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
      <div
        id={contentId}
        hidden={!expanded}
        className="divide-y divide-border border-t border-border"
      >
        {expanded && (
          <>
            {service && (
              <div className="grid gap-3 p-4 sm:px-5 @3xl:grid-cols-[minmax(0,1fr)_auto] @3xl:items-center">
                <div>
                  <PanelHeading as="h4" icon={Plug} className="text-sm">
                    服务配置
                  </PanelHeading>
                  <p className="mt-1 text-xs text-secondary">
                    查看接口和计费信息。单价和转写前的音量可单独调整并发布。
                  </p>
                </div>
                <div className="grid min-w-0 gap-2 @sm:grid-cols-[minmax(0,1fr)_auto] @3xl:w-80 [&>span]:min-w-0">
                  <Select
                    aria-label="选择外部服务"
                    className="w-full min-w-0 truncate"
                    value={service.key}
                    onChange={(e) => setSelected(e.target.value)}
                  >
                    {data.catalog.map((item) => (
                      <option key={item.key} value={item.key}>
                        {item.name}
                      </option>
                    ))}
                  </Select>
                  <Button onClick={() => openDetail(service.key)}>
                    查看配置
                    <ChevronRight aria-hidden />
                  </Button>
                </div>
              </div>
            )}
            {Boolean(data.scenes?.length) && (
              <div className="flex flex-wrap items-center justify-between gap-3 p-4 sm:px-5">
                <div className="min-w-0 flex-auto">
                  <PanelHeading as="h4" icon={Brain} className="text-sm">
                    模型参数与评测
                  </PanelHeading>
                  <p className="mt-1 text-xs text-secondary">
                    设置回答长度和等待时间，对比 Flash 与 Pro 的效果，决定何时自动升级。
                  </p>
                </div>
                <SceneRoutes advanced data={data} policy={policy} update={update} />
              </div>
            )}
            <div className="flex flex-wrap items-center justify-between gap-3 p-4 sm:px-5">
              <div>
                <PanelHeading as="h4" icon={History} className="text-sm">
                  策略版本
                </PanelHeading>
                <p className="mt-1 text-xs text-secondary">
                  载入历史策略后可先检查草稿，再决定是否发布。密钥和价格保持不变。
                </p>
              </div>
              <Button onClick={openHistory}>
                <History aria-hidden />
                版本历史
              </Button>
            </div>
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
          </>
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
          价格单独发布。修改开关后，请回到外部服务页面发布策略。
        </span>
        <DialogClose asChild>
          <Button>完成</Button>
        </DialogClose>
      </DialogFooter>
    </>
  );
}

function PolicyEditor({
  policy,
  update,
  data,
}: {
  policy: ServicePolicy;
  update: (next: ServicePolicy) => void;
  data: ExternalServicesState;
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
    <div className="space-y-4">
      <Panel
        icon={ShieldCheck}
        title="外部调用权限"
        description="这里可以缩小已授权范围。选择博主或场次不会自动授予使用权限。"
      >
        <div className="divide-y divide-border">
          <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 p-4 sm:px-5">
            <div>
              <h4 className="text-sm font-medium">暂停全部外部调用</h4>
              <p className="mt-1 text-xs text-secondary">
                开启并发布后，新的转写、校对等付费任务会等待。直播照常录制，已预留费用的请求仍可继续。
              </p>
            </div>
            <Switch
              label="暂停全部外部调用"
              checked={policy.paused}
              onChange={(paused) => update({ ...policy, paused })}
            />
          </div>
          <div className="space-y-3 px-4 py-4 sm:px-5">
            <label className="flex flex-wrap items-center justify-between gap-2 text-sm font-medium">
              调用范围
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
              <div className="space-y-2">
                <p className="text-xs text-secondary">
                  可以选择已有{policy.scope === "creators" ? "博主" : "场次"}
                  或粘贴完整编号。
                </p>
                <Select
                  aria-label={policy.scope === "creators" ? "选择博主" : "选择直播场次"}
                  value=""
                  onChange={(e) => addScope(e.target.value)}
                  className="w-full max-w-full"
                >
                  <option value="">选择{policy.scope === "creators" ? "博主" : "场次"}</option>
                  {scopeOptions
                    .filter(
                      (item) => visibleOptions.has(item.id) && !policy.scope_ids.includes(item.id),
                    )
                    .map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name}
                      </option>
                    ))}
                </Select>
                {policy.scope_ids.length === 0 && (
                  <p role="status" className="text-xs text-warning">
                    尚未选择{policy.scope === "creators" ? "博主" : "场次"}
                    。按当前设置发布后，所有新付费调用都会等待。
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
        </div>
      </Panel>
      <Panel
        icon={Wallet}
        title="限制每天和每月的花费"
        description="留空沿用系统预算，填写后取两者中较低的上限。例如系统每天 2 元，这里填 1 元，当天最多用 1 元。已用和预留都占额度。"
      >
        <div className="grid gap-4 px-4 py-4 sm:grid-cols-2 sm:px-5">
          <label className="grid gap-1.5 text-sm font-medium">
            每日花费上限（元）
            <Input
              inputMode="decimal"
              placeholder="留空沿用系统日预算"
              value={policy.daily_limit ?? ""}
              onChange={(e) => update({ ...policy, daily_limit: e.target.value || null })}
            />
            <span className="text-xs font-normal text-muted">
              系统日预算（含模拟） ¥{data.budget.daily_limit}，已用 ¥{data.budget.day_spent}，预留 ¥
              {data.budget.day_reserved}
            </span>
          </label>
          <label className="grid gap-1.5 text-sm font-medium">
            每月花费上限（元）
            <Input
              inputMode="decimal"
              placeholder="留空沿用系统月预算"
              value={policy.monthly_limit ?? ""}
              onChange={(e) => update({ ...policy, monthly_limit: e.target.value || null })}
            />
            <span className="text-xs font-normal text-muted">
              系统月预算（含模拟） ¥{data.budget.monthly_limit}，已用 ¥{data.budget.month_spent}
              ，预留 ¥{data.budget.month_reserved}
            </span>
          </label>
        </div>
      </Panel>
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
              <table className="w-full text-left text-xs @max-2xl:block">
                <thead className="column-heading bg-surface-muted text-secondary @max-2xl:sr-only">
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
            <p className="px-4 py-10 text-center text-sm text-muted">
              {data.recent_usage.length ? "没有匹配的调用记录" : "暂无真实外部服务费用记录。"}
            </p>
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

function TranscriptGuide({ data }: { data: ExternalServicesState }) {
  const policy = data.published.policy;
  const correction = data.scenes?.find((s) => s.code === "PT-025");
  const route = policy.routes?.["PT-025"] ?? correction?.defaults;
  const model = route?.model === "pro" ? "Pro" : "Flash";
  return (
    <details className="rounded-md bg-surface-muted/60 text-sm">
      <summary className="cursor-pointer rounded-md px-3 py-2 font-medium focus-visible:ring-2 focus-visible:ring-accent">
        <PanelHeading as="span" icon={CircleHelp} className="inline-flex align-middle">
          直播逐字稿要怎么设置？
        </PanelHeading>
      </summary>
      <div className="space-y-2 px-3 pb-3 leading-6 text-secondary">
        <p>
          录制负责保存音视频。ASR 把声音转成逐字稿，自动校对再用文字模型检查用词。两步分别计费。
        </p>
        {route && (
          <p>
            已发布的校对设置使用 {model}
            {route.upgrade_chars > 0 ? "，符合条件时改用 Pro" : ""}。在「模型分配」里搜索 PT-025
            可修改。更换模型不需要重新填写密钥。
          </p>
        )}
        {policy.paused && <p className="text-warning">已暂停新的付费调用，转写和校对需要等待。</p>}
        {policy.disabled_service_keys?.includes("deepseek.asr") && (
          <p className="text-warning">已禁止 ASR 调用，新的录音无法通过此服务转写。</p>
        )}
        {route &&
          policy.disabled_service_keys?.includes(
            route.model === "pro" ? "deepseek.pro" : "deepseek.flash",
          ) && <p className="text-warning">已禁止 {model} 调用，需要使用它的校对任务会等待。</p>}
        <p>
          逐字稿没有更新时，先看「调用策略与预算」是否允许这个场次、预算是否用完，再到「调用记录」查看最近的请求。这里只显示已发布的设置，实际运行还需要场次授权。
        </p>
      </div>
    </details>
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
  const [draft, setDraft] = useTabState<Draft | null>("external-service-policy-draft", null);
  const [strategyOpen, setStrategyOpen] = useState(false);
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
      setNotice(`V${version.revision} 已发布`);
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
      <section aria-label="常用设置" className="space-y-4">
        <div className="surface-panel space-y-3 p-4 sm:p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="flex items-center gap-2 text-base font-semibold">
              <Plug aria-hidden className="size-5 text-accent" />
              外部服务管理
            </h2>
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone={published.policy.paused ? "warning" : "success"}>
                {published.policy.paused ? "调用已暂停" : "按授权范围调用"}
              </StatusBadge>
              <Badge>
                {published.revision === 0 ? "初始策略 V0" : `已发布 V${published.revision}`}
              </Badge>
            </div>
          </div>
          <div className="border-t border-border pt-3">
            <PanelHeading as="h3" icon={ListChecks} className="mb-2 text-sm">
              常用设置
            </PanelHeading>
            <div className="grid gap-2 @md:grid-cols-3 [&_button]:px-2">
              <SceneRoutes data={data} policy={policy} update={update} />
              <Button onClick={() => setStrategyOpen(true)}>
                <SlidersHorizontal aria-hidden />
                调用策略与预算
              </Button>
              <Button onClick={() => setUsageOpen(true)}>
                <Activity aria-hidden />
                调用记录
              </Button>
            </div>
          </div>
          <TranscriptGuide data={data} />
          {notice && (
            <p role="status" className="text-sm text-success">
              {notice}
            </p>
          )}
        </div>
        <ServiceInventory data={data} policy={policy} update={update} />
      </section>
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
          aria-label="策略草稿"
          className="draft-actions rounded-lg border border-accent/40 bg-surface px-3 py-3 shadow-lg sm:px-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone="warning">未发布草稿</StatusBadge>
              <span className="text-xs text-secondary @max-lg:hidden">
                发布后生效，密钥与价格单独保存
              </span>
            </div>
            <div className="flex items-center gap-2 @max-sm:grid @max-sm:w-full @max-sm:grid-cols-2 @max-sm:[&_button]:px-1">
              <Button disabled={mutation.isPending} onClick={() => setDiscard(true)}>
                放弃草稿
              </Button>
              <Button
                variant="primary"
                disabled={!canPublish || mutation.isPending}
                onClick={() => setConfirm(true)}
              >
                <Save className="@max-sm:hidden" aria-hidden />
                发布策略
              </Button>
            </div>
          </div>
          <div className="app-scrollbar max-h-[18dvh] overflow-y-auto overscroll-contain empty:hidden">
            {!strategyOpen && invalidLimits && (
              <p role="alert" className="mt-2 text-sm text-danger">
                每日花费上限不能超过每月花费上限。
              </p>
            )}
            {stale && (
              <p role="alert" className="mt-3 text-sm text-warning">
                已发布版本发生变化，请放弃当前草稿或将历史版本载入为新草稿。
              </p>
            )}
            {invalidScene && (
              <p role="alert" className="text-sm text-danger">
                {invalidScene[0]} 的模型参数或升级条件无效，请展开高级设置，进入“模型参数”修改。
              </p>
            )}
            {!moneyOk(policy.daily_limit) && (
              <p role="alert" className="mt-3 text-sm text-danger">
                日额度金额格式无效。
              </p>
            )}
            {!moneyOk(policy.monthly_limit) && (
              <p role="alert" className="mt-3 text-sm text-danger">
                月额度金额格式无效。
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
      <Dialog open={strategyOpen} onOpenChange={setStrategyOpen}>
        <DialogContent variant="large" className="@container">
          <DialogHeader>
            <DialogTitle icon={SlidersHorizontal}>调用策略与预算</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>完成编辑后，请回到外部服务页面点击“发布策略”。</DialogDescription>
            <div className="mt-4">
              <PolicyEditor data={data} policy={policy} update={update} />
              {invalidLimits && (
                <p role="alert" className="mt-2 text-sm text-danger">
                  每日花费上限不能超过每月花费上限。
                </p>
              )}
              {(!moneyOk(policy.daily_limit) || !moneyOk(policy.monthly_limit)) && (
                <p role="alert" className="mt-2 text-sm text-danger">
                  请输入非负金额，最多 8 位小数。
                </p>
              )}
            </div>
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button variant="primary">完成编辑</Button>
            </DialogClose>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog open={usageOpen} onOpenChange={setUsageOpen}>
        <DialogContent variant="detail" className="@container">
          <UsagePanel data={data} refresh={refresh} refreshing={refreshing} />
        </DialogContent>
      </Dialog>
      <Dialog open={historyOpen} onOpenChange={setHistoryOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle icon={History}>调用策略版本历史</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              载入只会生成草稿，发布后才影响新请求。密钥与价格不会随策略回退。
            </DialogDescription>
            {history.isPending && <InlineLoading label="正在读取版本" />}
            {history.isError && (
              <ReadFailure
                name="策略版本"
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
                      {version.published_at
                        ? formatBeijingTime(version.published_at)
                        : "初始授权策略"}{" "}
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
                    载入为新草稿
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
            <DialogTitle icon={TriangleAlert}>放弃未发布的策略草稿？</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>继续使用当前已发布策略，未发布修改将丢失。</DialogDescription>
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
              放弃草稿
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
              <DialogDescription>当前未发布草稿会被替换。</DialogDescription>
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
            <DialogTitle icon={Send}>发布调用策略</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              确认后，新请求按以下设置执行。已授权的场次和系统预算上限保持不变。
            </DialogDescription>
            <div className="mt-4 space-y-1 text-sm text-secondary">
              <p>调用状态：{policy.paused ? "暂停全部" : "允许已授权调用"}</p>
              {data.catalog
                .filter(
                  (s) =>
                    policy.disabled_service_keys?.includes(s.key) &&
                    !published.policy.disabled_service_keys?.includes(s.key),
                )
                .map((s) => (
                  <p className="text-warning" key={s.key}>
                    将禁止 {s.name}，依赖它的新任务会等待。
                  </p>
                ))}
              {policy.scope !== "authorized" && policy.scope_ids.length === 0 && (
                <p className="text-warning">名单为空，所有新付费调用都会等待。</p>
              )}
              <p>自定义模型分配 {Object.keys(policy.routes ?? {}).length} 项</p>
              {data.scenes
                ?.filter(
                  (s) =>
                    JSON.stringify(policy.routes?.[s.code]) !==
                    JSON.stringify(published.policy.routes?.[s.code]),
                )
                .map((s) => {
                  const r = policy.routes?.[s.code] ?? s.defaults;
                  return (
                    <p key={s.code}>
                      {s.name} · {r.model === "pro" ? "Pro" : "Flash"}
                      {r.upgrade_chars > 0
                        ? " → Pro（" + String(r.upgrade_chars) + " 字符）"
                        : ""}{" "}
                      · 思考
                      {r.thinking ? "开启" : "关闭"} · {r.max_tokens} Token · {r.timeout_seconds} 秒
                    </p>
                  );
                })}
              <p>A 股数据源：{providerNames[policy.a_share_provider ?? data.a_share_provider]}</p>
              {published.policy.disabled_service_keys?.some(
                (key) =>
                  (key === "hithink.financial" || key === "tushare.financial") &&
                  !policy.disabled_service_keys?.includes(key),
              ) && (
                <p className="text-warning">
                  将解除旧版 A
                  股服务限制，只有选中来源可申请调用。原有凭据、授权和预算限制仍然有效。
                </p>
              )}
              <p>
                限制服务：{(policy.disabled_service_keys ?? []).length} 个，另限制{" "}
                {policy.disabled_provider_ids.length} 项后台配置；范围：
                {policy.scope === "authorized"
                  ? "所有已授权的博主和场次"
                  : `${policy.scope_ids.length} 个${policy.scope === "creators" ? "博主" : "场次"}`}
              </p>
              <p>
                每日花费上限：{policy.daily_limit ?? "沿用系统预算"}；每月花费上限：
                {policy.monthly_limit ?? "沿用系统预算"}
              </p>
            </div>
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
              确认发布
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export function ExternalServicesPage() {
  const query = useQuery({ queryKey: root, queryFn: ({ signal }) => loadExternalServices(signal) });
  if (query.isPending) return <PanelLoading label="读取外部服务管理" />;
  if (!query.data)
    return (
      <section className="surface-panel p-4">
        <h2 className="mb-3 flex items-center gap-2 text-lg font-semibold">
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
