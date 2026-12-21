import { measureDraft } from "../../lib/stickyOffset";
import { Pagination } from "../../components/Pagination";
import { useCursorPagination, usePagination } from "../../lib/usePagination";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AudioLines,
  Bot,
  Brain,
  ChartCandlestick,
  Globe,
  ScanText,
  FileSearch,
  Sparkles,
  ChevronRight,
  CircleAlert,
  History,
  Plug,
  RefreshCw,
  Save,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { useState } from "react";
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
    <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent @max-sm:hidden">
      <Icon aria-hidden className="size-[18px]" />
    </span>
  );
}

function Panel({
  title,
  description,
  children,
}: {
  title: string;
  description?: string | undefined;
  children: React.ReactNode;
}) {
  return (
    <section className="surface-panel overflow-clip">
      <div className="border-b border-border px-4 py-3 sm:px-5">
        <h3 className="text-sm font-semibold">{title}</h3>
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
            {service.registered_active ? "已登记" : "部署未启用"}
          </StatusBadge>
        </div>
        <p className="mt-1 break-all text-sm text-secondary">{service.model_id}</p>
        <p className="mt-1 break-all text-xs text-muted">
          {service.endpoint ?? "接口由适配器管理"}
        </p>
        <p className="mt-1 text-xs text-muted">
          {service.provider === "deepseek"
            ? "DeepSeek 统一凭据"
            : service.credential_managed
              ? "凭据由部署安全管理"
              : "尚未登记凭据引用"}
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
          <p>暂无已登记价格快照</p>
        )}
      </div>
      <div className="flex items-center gap-2">
        <span className="text-xs text-secondary">{enabled ? "允许准入" : "限制调用"}</span>
        <Switch
          label={`${service.model_id} 调用准入`}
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
  openDetail,
}: {
  data: ExternalServicesState;
  policy: ServicePolicy;
  update: (next: ServicePolicy) => void;
  openDetail: (key: ServiceCatalogEntry["key"]) => void;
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
  const unmatched = data.providers.filter(
    (provider) => !data.catalog.some((item) => item.registration_ids.includes(provider.id)),
  );
  const other = usePagination(unmatched, "services.other.page", "", 10);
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
          title={title}
          description={
            category === "financial"
              ? "凭据按服务单独保存，配置备用来源不会切换当前来源。"
              : "准入开关仅控制调用权限，实际使用仍需完成接入和授权。"
          }
        >
          {category === "ai" && <DeepSeekCredentialCard />}
          {category === "financial" && (
            <fieldset className="mt-4 min-w-0 border-b border-border px-4 pb-4 sm:px-5">
              <legend className="text-sm font-medium">A 股数据源（必选其一）</legend>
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
                              ? "策略限制调用"
                              : service.registered_active
                                ? "已登记"
                                : "待正式接入"}
                          </span>
                        </span>
                      </label>
                      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border py-2.5">
                        <FinancialCredential service={service} />
                        <Button
                          variant="ghost"
                          size="compact"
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
                className="group grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-2 px-4 py-3 transition-colors hover:bg-surface-muted/50 sm:px-5 @3xl:grid-cols-[minmax(0,1fr)_auto_8rem]"
              >
                <button
                  type="button"
                  onClick={() => openDetail(service.key)}
                  className="flex min-w-0 items-center gap-3 rounded text-left focus-visible:ring-2 focus-visible:ring-accent"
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
                      ? "已登记"
                      : service.registration_ids.length
                        ? "登记未启用"
                        : "待正式接入"}
                  </StatusBadge>
                  {category === "financial" && <FinancialCredential service={service} />}
                </div>
                <div className="col-start-2 row-start-1 flex justify-end items-center gap-2 @3xl:col-auto @3xl:row-auto">
                  <span className="hidden text-xs text-secondary @md:inline">
                    {disabled.includes(service.key) ? "限制调用" : "允许准入"}
                  </span>
                  <Switch
                    label={`${service.name} 调用准入`}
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
      {unmatched.length > 0 && (
        <Panel title="其他登记配置">
          <div className="divide-y divide-border">
            {other.items.map((service) => (
              <ServiceRow key={service.id} service={service} policy={policy} onChange={update} />
            ))}
          </div>
          <Pagination sticky {...other.controls} />
        </Panel>
      )}
    </div>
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
        <DialogTitle className="flex items-center gap-3">
          <ServiceIcon service={service} />
          {service.name}
        </DialogTitle>
      </DialogHeader>
      <DialogBody>
        <DialogDescription>{service.purpose}</DialogDescription>
        <dl className="my-4 grid grid-cols-[4.5rem_minmax(0,1fr)] gap-x-3 gap-y-2 rounded-lg bg-surface-muted/60 p-3 text-sm sm:grid-cols-[6rem_minmax(0,1fr)] sm:p-4 [&_dd]:break-words">
          <dt className="text-secondary">接口地址</dt>
          <dd className="break-all">{service.endpoint}</dd>
          <dt className="text-secondary">凭据类型</dt>
          <dd>
            {service.credential_fields.join("、")}
            {service.provider === "deepseek" && " · DeepSeek 统一凭据"}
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
        {(service.key === "deepseek.asr" ||
          service.key === "deepseek.flash" ||
          service.key === "deepseek.pro") && (
          <div className="mb-4">
            <ServiceRuntimeConfig serviceKey={service.key} />
          </div>
        )}
        <Panel title="适配器登记与计费">
          {registrations.length ? (
            <div className="divide-y divide-border">
              {registrationPage.items.map((row) => (
                <ServiceRow key={row.id} service={row} policy={policy} onChange={update} />
              ))}
            </div>
          ) : (
            <p className="p-4 text-sm text-secondary">尚无正式适配器登记和价格快照。</p>
          )}
          <Pagination {...registrationPage.controls} />
        </Panel>
      </DialogBody>
      <DialogFooter>
        <span className="mr-auto text-xs text-secondary">价格单独发布，准入修改随策略发布。</span>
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
  const scopePage = useCursorPagination(
    "services.scope.options.page",
    policy.scope,
    scopeQuery.data?.pages.length ?? 0,
    scopeQuery,
  );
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
      <Panel title="外部调用权限" description="仅收紧当前已授权的真实外部调用范围。录制照常运行。">
        <div className="divide-y divide-border">
          <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 p-4 sm:px-5">
            <div>
              <h4 className="text-sm font-medium">暂停全部外部调用</h4>
              <p className="mt-1 text-xs text-secondary">
                发布后新付费准入等待，已预留请求按原授权处理。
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
                <option value="authorized">沿用部署授权</option>
                <option value="creators">仅指定博主</option>
                <option value="sessions">仅指定场次</option>
              </Select>
            </label>
            {policy.scope !== "authorized" && (
              <div className="space-y-2">
                <p className="text-xs text-secondary">
                  可以选择已有{policy.scope === "creators" ? "博主" : "场次"}
                  或粘贴完整编号。空列表禁止新调用。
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
        title="附加预算上限"
        description="金额为人民币，留空沿用部署预算。附加额度只能收紧既有授权及日/月上限。"
      >
        <div className="grid gap-4 px-4 py-4 sm:grid-cols-2 sm:px-5">
          <label className="grid gap-1.5 text-sm font-medium">
            每日附加上限（元）
            <Input
              inputMode="decimal"
              placeholder="沿用部署日预算"
              value={policy.daily_limit ?? ""}
              onChange={(e) => update({ ...policy, daily_limit: e.target.value || null })}
            />
            <span className="text-xs font-normal text-muted">
              账本日限额（含模拟） ¥{data.budget.daily_limit}，已用 ¥{data.budget.day_spent}，预留 ¥
              {data.budget.day_reserved}
            </span>
          </label>
          <label className="grid gap-1.5 text-sm font-medium">
            每月附加上限（元）
            <Input
              inputMode="decimal"
              placeholder="沿用部署月预算"
              value={policy.monthly_limit ?? ""}
              onChange={(e) => update({ ...policy, monthly_limit: e.target.value || null })}
            />
            <span className="text-xs font-normal text-muted">
              账本月限额（含模拟） ¥{data.budget.monthly_limit}，已用 ¥{data.budget.month_spent}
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
        <DialogTitle>调用记录</DialogTitle>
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
          最近 50 笔真实服务预留及入账金额，含供应商报告或系统估算。待对账金额仍保留。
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
                    <th className="px-3 py-3">账本金额</th>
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
                        <span className="text-muted @2xl:hidden">账本 </span>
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
      <div className="surface-panel space-y-3 p-4 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-base font-semibold">
            <Plug aria-hidden className="size-5 text-accent" />
            外部服务管理
          </h2>
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge tone={published.policy.paused ? "warning" : "success"}>
              {published.policy.paused ? "调用已暂停" : "按授权准入"}
            </StatusBadge>
            <Badge>
              {published.revision === 0 ? "初始策略 V0" : `已发布 V${published.revision}`}
            </Badge>
          </div>
        </div>
        <div className="grid grid-cols-2 gap-2 @xl:grid-cols-4 [&_button]:px-1 @max-xs:[&_svg]:hidden">
          <SceneRoutes data={data} policy={policy} update={update} />
          <Button onClick={() => setStrategyOpen(true)}>
            <SlidersHorizontal aria-hidden />
            调用策略
          </Button>
          <Button onClick={() => setUsageOpen(true)}>
            <Activity aria-hidden />
            调用记录
          </Button>
          <Button onClick={() => setHistoryOpen(true)}>
            <History aria-hidden />
            版本历史
          </Button>
        </div>
        {notice && (
          <p role="status" className="text-sm text-success">
            {notice}
          </p>
        )}
      </div>
      <ServiceInventory data={data} policy={policy} update={update} openDetail={setDetailKey} />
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
                发布后生效，凭据与价格单独保存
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
                每日附加上限不能超过每月附加上限。
              </p>
            )}
            {stale && (
              <p role="alert" className="mt-3 text-sm text-warning">
                已发布版本发生变化，请放弃当前草稿或将历史版本载入为新草稿。
              </p>
            )}
            {invalidScene && (
              <p role="alert" className="text-sm text-danger">
                {invalidScene[0]} 的模型参数或升级条件无效，请在模型分配中修改。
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
            <DialogTitle>调用策略</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>调整调用范围及附加预算，完成编辑后可统一发布。</DialogDescription>
            <div className="mt-4">
              <PolicyEditor data={data} policy={policy} update={update} />
              {invalidLimits && (
                <p role="alert" className="mt-2 text-sm text-danger">
                  每日附加上限不能超过每月附加上限。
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
            <DialogTitle>调用策略版本历史</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              选择历史版本载入为新草稿，经确认发布后影响新调用准入。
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
                      · {version.policy.paused ? "暂停" : "允许准入"}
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
            <DialogTitle>放弃未发布的策略草稿？</DialogTitle>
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
              <DialogTitle>载入历史 V{restore.revision}</DialogTitle>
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
            <DialogTitle>发布调用策略</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              新外部调用准入将使用这版限制；现有部署的场次授权、凭据及预算上限仍然生效。
            </DialogDescription>
            <div className="mt-4 space-y-1 text-sm text-secondary">
              <p>调用状态：{policy.paused ? "暂停全部" : "允许已授权调用"}</p>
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
                {policy.disabled_provider_ids.length} 项登记配置；范围：
                {policy.scope === "authorized"
                  ? "部署授权"
                  : `${policy.scope_ids.length} 个${policy.scope === "creators" ? "博主" : "场次"}`}
              </p>
              <p>
                日附加限额：{policy.daily_limit ?? "沿用部署额度"}；月附加限额：
                {policy.monthly_limit ?? "沿用部署额度"}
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
  if (query.isPending) return <InlineLoading label="读取外部服务管理" />;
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
