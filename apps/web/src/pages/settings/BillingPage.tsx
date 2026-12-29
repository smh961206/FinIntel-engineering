import { billingCheckAdvice } from "../taskGuidance";
import { useEffect, useRef, useState } from "react";
import { DateRangePicker } from "../../components/ui/date-range-picker";
import { SearchInput } from "../../components/ui/search-input";
import { useDebouncedValue } from "../../lib/useDebouncedValue";
import { EmptyState } from "../../components/states";
import { PanelTitle } from "../../components/PanelHeader";
import { BillingSummary, UsageBreakdown, type Grouping } from "./BillingSummary";
import { Disclosure, SectionTitle } from "./SettingsUi";
import { CostComposition } from "./CostComposition";
import { BillingAnalysis } from "./BillingAnalysis";
import { BillEvidence } from "./BillEvidence";
import { formatUsage } from "../../lib/usage";
import { measureToolbar } from "../../lib/stickyOffset";
import { Pagination } from "../../components/Pagination";
import { useCursorPagination } from "../../lib/usePagination";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, RefreshCw, X } from "lucide-react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import {
  externalServicesQueryKey,
  loadExternalServices,
  loadServiceUsage,
  type ExternalServicesState,
  type ServiceUsage,
  type UsageQuery,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { Button } from "../../components/ui/button";
import { Select } from "../../components/ui/select";
import { StatusBadge } from "../../components/ui/badge";
import { InlineLoading } from "../../components/ui/skeleton";
import { PanelLoading } from "../../components/Loading";
import { formatBeijingTime, formatMoney, type DisplayPrecision } from "../../lib/utils";
import { useTabState } from "../../stores/tabState";
import { billableTaskKindGroups, taskKinds } from "../taskPresentation";
import { TaskReference, TaskReturn } from "../TaskReference";
import { useVisibleRecords } from "../useCallLookup";
import {
  billFocus,
  isBillingId,
  reservationTask,
  reservationOrigin,
  useTaskHref,
} from "../billingNavigation";
import { costSourceLabels } from "../taskBill";

const root = externalServicesQueryKey;
const providerNames: Record<string, string> = {
  deepseek: "DeepSeek",
  hithink: "同花顺",
  tushare: "Tushare",
  longbridge: "Longbridge",
};
const stateNames: Record<string, string> = {
  reserved: "已预留",
  submitted: "调用中",
  settled: "已结算",
  unknown: "待对账",
  released: "已释放",
};
const maxQueryLength = 120;
const initialUsageFilters = {
  dates: { from: "", to: "" },
  search: "",
  provider: "",
  kind: "",
  state: "" as NonNullable<UsageQuery["state"]> | "",
};
const ordinaryPageKey = "services.usage.page";

function hasUsageFilters({ dates, search, provider, kind, state }: typeof initialUsageFilters) {
  return !!(search || dates.from || dates.to || provider || kind || state);
}

function Reservation({ item }: { item: ServiceUsage }) {
  const href = useTaskHref(item.task_id, false);
  const origin = reservationOrigin(item.task_id ?? undefined, item.reservation_id);
  const label = "预留 #" + item.reservation_id.slice(0, 8);
  if (!href || !origin || !["settled", "submitted", "unknown"].includes(item.state))
    return <span title={item.reservation_id}>{label}</span>;
  return (
    <Link
      to={href}
      data-billing-call=""
      state={origin}
      title={item.reservation_id}
      className="inline-flex min-h-8 items-center gap-x-1 rounded-control whitespace-nowrap text-accent hover:underline focus-visible:outline-accent pointer-coarse:min-h-11"
    >
      <span className="font-mono">{label}</span>
      <span>定位调用</span>
    </Link>
  );
}

function TaskCell({ item }: { item: ServiceUsage }) {
  return (
    <TaskReference
      state={{ billingRow: reservationOrigin(item.task_id ?? undefined, item.reservation_id) }}
      taskId={item.task_id}
      kind={item.task_kind}
      stage={item.task_stage}
      contentTitle={item.content_title}
      creatorName={item.creator_name}
    />
  );
}

function UsageRecords({
  data,
  unknown,
  precision,
  toggle,
}: {
  data: ExternalServicesState;
  unknown: boolean;
  precision: DisplayPrecision;
  toggle: () => void;
}) {
  const client = useQueryClient();
  const [saved, saveFilters] = useTabState(
    unknown ? "services.usage.unresolved.filters" : "services.usage.filters",
    initialUsageFilters,
  );
  const [ordinaryPage] = useTabState(ordinaryPageKey, { page: 0 });
  const [scoped, saveScoped] = useTabState("services.usage.scope", {
    source: "",
    filters: initialUsageFilters,
  });
  const [url, setUrl] = useSearchParams();
  const location = useLocation();
  const visit = location.key;
  const origin: unknown = location.state;
  const focus = billFocus(origin);
  const [notFound, setNotFound] = useState("");
  const [grouping, setGrouping] = useTabState<Grouping>(
    unknown ? "services.usage.unresolved.grouping" : "services.usage.grouping",
    "",
  );
  const reservation = url.get("reservation");
  const source = (reservation ?? url.get("task"))?.toLowerCase() ?? null;
  const scopeKey =
    source === null ? "" : (reservation !== null ? "reservation:" : "task:") + source;
  const validSource =
    source === null ||
    (url.getAll("task").length <= 1 &&
      url.getAll("reservation").length <= 1 &&
      isBillingId(source));
  const filters = scopeKey
    ? scoped.source === scopeKey
      ? scoped.filters
      : initialUsageFilters
    : saved;
  function setFilters(next: typeof initialUsageFilters) {
    if (scopeKey) saveScoped({ source: scopeKey, filters: next });
    else saveFilters(next);
  }
  function removeSource(restorePrevious = false) {
    const next = new URLSearchParams(url);
    next.delete("reservation");
    next.delete("task");
    if (validSource && !restorePrevious) saveFilters(filters);
    if (!next.size) next.set("tab", "calls");
    setUrl(next, { replace: true });
  }
  const { dates, search, provider, kind, state } = filters;
  const keyword = search.trim();
  const debounced = useDebouncedValue(keyword);
  const searching = !!keyword && debounced !== keyword;
  // 服务端按空白拆词并取交集，完整 UUID 只匹配任务或预留编号。
  // 输入防抖只控制发请求的时机，切换范围时分页身份立即按新条件计算。
  const q = [source, keyword].filter(Boolean).join(" ");
  const params: UsageQuery = {
    ...(q && { q }),
    ...(source && (reservation !== null ? { reservation_id: source } : { task_id: source })),
    ...(grouping && { group_by: grouping }),
    ...(dates.from && { date_from: dates.from }),
    ...(dates.to && { date_to: dates.to }),
    ...(provider && { provider }),
    ...(kind && {
      task_kind: billableTaskKindGroups.find((group) => group.id === kind)?.kinds.join(",") ?? kind,
    }),
    ...(unknown ? { state: "unknown" as const } : state ? { state } : {}),
  };
  const clearable = hasUsageFilters(filters);
  const size = 10;
  const usage = useInfiniteQuery({
    queryKey: [...root, "usage", scopeKey, params],
    enabled: validSource && !searching,
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      loadServiceUsage({ ...params, limit: size, ...(pageParam && { cursor: pageParam }) }, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    refetchInterval: 10000,
  });
  const pagination = useCursorPagination(
    scopeKey
      ? "services.usage.scope.page"
      : unknown
        ? "services.usage.unresolved.page"
        : ordinaryPageKey,
    JSON.stringify(scopeKey ? [scopeKey, params] : params),
    usage,
    size,
  );
  const visible = useVisibleRecords(usage);
  // q 对完整编号同时匹配任务和预留。任一页出现其他归属时，整组结果和总数都不可信。
  const field = reservation !== null ? "reservation_id" : "task_id";
  const originalTask = reservation ? reservationTask(origin, reservation) : null;
  const mismatch =
    (unknown &&
      visible?.pages.some((page) => page.items.some((item) => item.state !== "unknown"))) ||
    (source !== null &&
      visible?.pages.some((page) =>
        page.items.some(
          (item) =>
            item[field]?.toLowerCase() !== source ||
            (originalTask &&
              item.task_id &&
              item.task_id.toLowerCase() !== originalTask.toLowerCase()),
        ),
      ));
  const records = mismatch ? undefined : visible;
  const rows = records?.pages[pagination.page]?.items ?? [];
  // 只在首次进入指定范围时显示明细。慢请求和定时刷新不能打断用户筛选。
  const results = useRef<HTMLDivElement>(null);
  const stateFilter = useRef<HTMLSelectElement>(null);
  const handled = useRef<string | null>(null);
  const loading = usage.isFetching || usage.isPending;
  const single = reservation !== null && rows.length === 1 && records?.pages[0]?.total_count === 1;
  useEffect(() => {
    if ((!source && !focus) || !validSource || handled.current === visit) return;
    const stop = () => {
      handled.current = visit;
    };
    if (loading) {
      const controller = new AbortController();
      for (const event of ["pointerdown", "keydown", "wheel", "touchstart", "focusin"])
        window.addEventListener(event, stop, { capture: true, signal: controller.signal });
      return () => controller.abort();
    }
    const body = results.current;
    if (!body || usage.isError) return;
    if (focus) {
      const page = records?.pages.findIndex((p) =>
        p.items.some(
          (item) => item.reservation_id === focus.reservation && item.task_id === focus.task,
        ),
      );
      if (page != null && page >= 0 && page !== pagination.page) {
        pagination.goToLoadedPage(page);
        return;
      }
      stop();
      const row = body.querySelector<HTMLElement>('[data-reservation="' + focus.reservation + '"]');
      const link = row?.querySelector<HTMLAnchorElement>(
        focus.link === "task" ? "[data-task-cell] a" : "[data-billing-call]",
      );
      if (page == null || page < 0 || !link) {
        setNotFound(visit);
        return;
      }
      link.focus({ preventScroll: true });
      link.scrollIntoView({ block: "center" });
      return;
    }
    stop();
    // 只有单笔预留可直接聚焦「定位调用」。任务范围只滚到明细。
    const link = single ? body.querySelector<HTMLAnchorElement>("[data-billing-call]") : null;
    link?.focus({ preventScroll: true });
    (link ?? body.querySelector("tbody tr") ?? body).scrollIntoView({ block: "center" });
  }, [visit, source, validSource, loading, usage.isError, single, focus, records, pagination]);
  if (!validSource)
    return (
      <section aria-label="调用记录" className="surface-panel">
        <EmptyState
          compact
          title="来源编号无效，无法定位调用记录"
          action={
            <Button size="compact" onClick={() => removeSource(true)}>
              移除无效范围
            </Button>
          }
        />
      </section>
    );
  const providers = [
    ...new Set([...data.providers.map((item) => item.provider), ...(provider ? [provider] : [])]),
  ];
  return (
    <>
      <section aria-label="调用记录" className="surface-panel relative overflow-clip">
        <PanelTitle
          icon={Activity}
          title={unknown ? "待核实费用" : "调用记录"}
          summary={
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="compact"
                variant="ghost"
                aria-pressed={precision === "exact"}
                onClick={toggle}
              >
                {precision === "exact" ? "简洁显示" : "查看精确值"}
              </Button>
              {records ? (
                <span className="text-xs tabular-nums text-secondary">
                  共 {records.pages[0]?.total_count ?? 0} 笔
                </span>
              ) : null}
            </div>
          }
        />
        <div ref={measureToolbar} className="list-toolbar grid gap-2">
          {source && (
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <Button
                variant="ghost"
                size="compact"
                className="min-w-0 max-w-full justify-self-start bg-accent-soft text-accent hover:bg-accent/15"
                aria-label={reservation ? "移除预留范围" : "移除任务范围"}
                title={source}
                onClick={() => removeSource()}
              >
                <span className="shrink-0">
                  {mismatch
                    ? reservation
                      ? "预留编号"
                      : "任务编号"
                    : reservation
                      ? "已按预留编号定位"
                      : "已按任务编号筛选"}
                </span>
                <span className="truncate">{source}</span>
                <X aria-hidden className="shrink-0" />
              </Button>
              {(hasUsageFilters(saved) || ordinaryPage.page > 0) && (
                <Button size="compact" variant="ghost" onClick={() => removeSource(true)}>
                  恢复之前的筛选
                </Button>
              )}
            </div>
          )}
          <div className="grid min-w-0 gap-2 @2xl:flex @2xl:items-center">
            <SearchInput
              key={scopeKey || "normal"}
              label="搜索调用记录"
              placeholder="搜索服务、模型、任务、直播标题或博主"
              maxLength={source ? maxQueryLength - source.length - 1 : maxQueryLength}
              value={search}
              onChange={(value) => setFilters({ ...filters, search: value })}
            />
            <DateRangePicker
              label="调用日期（北京时间）"
              value={dates}
              onChange={(value) => setFilters({ ...filters, dates: value })}
            />
          </div>
          <div className="grid grid-cols-2 gap-2 @md:grid-cols-3 @2xl:flex @2xl:items-center [&_select]:min-w-0 [&_select]:w-full [&>span]:min-w-0 [&>span]:flex-1">
            <Select
              aria-label="任务类型"
              value={kind}
              onChange={(e) => setFilters({ ...filters, kind: e.target.value })}
            >
              <option value="">全部类型</option>
              {billableTaskKindGroups.map((group) => (
                <optgroup key={group.id} label={group.label}>
                  <option value={group.id}>全部{group.label}</option>
                  {group.kinds.map((value) => (
                    <option key={value} value={value}>
                      {taskKinds[value]}
                    </option>
                  ))}
                </optgroup>
              ))}
            </Select>
            <Select
              aria-label="供应商"
              value={provider}
              onChange={(e) => setFilters({ ...filters, provider: e.target.value })}
            >
              <option value="">全部供应商</option>
              {providers.map((key) => (
                <option key={key} value={key}>
                  {providerNames[key] ?? key}
                </option>
              ))}
            </Select>
            {!unknown && (
              <Select
                ref={stateFilter}
                aria-label="结算状态"
                value={state}
                onChange={(e) => setFilters({ ...filters, state: e.target.value as typeof state })}
              >
                <option value="">全部状态</option>
                {Object.entries(stateNames).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </Select>
            )}
            <div className="col-span-2 flex flex-wrap items-center justify-end gap-2 @md:col-span-3">
              {!unknown && !!data.unknown_calls && state !== "unknown" && (
                <Button
                  size="compact"
                  variant="ghost"
                  onClick={() => {
                    setFilters({ ...filters, state: "unknown" });
                    stateFilter.current?.focus();
                  }}
                >
                  在当前范围查待对账
                </Button>
              )}
              {clearable && (
                <Button
                  size="compact"
                  variant="ghost"
                  onClick={() => setFilters(initialUsageFilters)}
                >
                  清除筛选
                </Button>
              )}
              <Button
                size="compact"
                loading={usage.isRefetching}
                disabled={usage.isFetching || searching}
                onClick={() => void client.invalidateQueries({ queryKey: root })}
              >
                <RefreshCw aria-hidden />
                刷新记录
              </Button>
            </div>
          </div>
        </div>
        <p className="px-4 pt-3 text-xs leading-5 text-secondary">
          {unknown
            ? billingCheckAdvice
            : "按北京时间的调用日期筛选，与入账日期可能不同。缓存已包含在输入 Token 中。"}
        </p>
        {notFound === visit && records && (
          <p role="status" className="px-4 pt-3 text-sm text-warning">
            当前已加载的账单中未找到原调用，已保留筛选条件。
          </p>
        )}
        {grouping || data.settlements || records?.pages[0]?.totals?.length ? (
          <details className="text-sm">
            <summary className="mx-4 mt-1 cursor-pointer py-2 text-xs font-medium text-accent pointer-coarse:min-h-11">
              查看筛选范围合计与分组
            </summary>
            <UsageBreakdown
              precision={precision}
              page={searching ? undefined : records?.pages[0]}
              grouping={grouping}
              onChange={setGrouping}
            />
          </details>
        ) : null}
        {(mismatch || (usage.isError && (!records || !usage.isFetchNextPageError))) && (
          <div className="px-4 py-3">
            <ReadFailure
              name="调用记录"
              message={
                mismatch
                  ? unknown
                    ? "记录包含其他结算状态，请重新核对。"
                    : "调用记录与来源编号不匹配，请重试或移除范围。"
                  : undefined
              }
              stale={!!records}
              retrying={usage.isFetching}
              retry={() => void usage.refetch()}
            />
          </div>
        )}
        {usage.isPending || searching ? (
          <div className="px-4 py-6">
            <InlineLoading label="读取调用记录" />
          </div>
        ) : (
          records && (
            <div ref={results} className="[overflow-wrap:anywhere]">
              {rows.length ? (
                <table
                  aria-label="调用记录"
                  className="data-table w-full table-fixed text-left @max-4xl:block"
                >
                  <thead className="column-heading bg-surface-muted text-xs text-secondary @max-4xl:sr-only">
                    <tr>
                      <th className="w-44 px-4 py-3">时间</th>
                      <th className="w-34 px-3 py-3">服务</th>
                      <th className="px-3 py-3">任务</th>
                      <th className="w-22 px-2 py-3">状态</th>
                      <th className="w-34 px-2 py-3 text-right">用量</th>
                      <th className="w-44 px-4 py-3 text-right">费用</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border @max-4xl:block [&_tr:hover]:bg-surface-muted/40">
                    {rows.map((item) => (
                      <tr
                        key={item.reservation_id}
                        data-reservation={item.reservation_id}
                        className="align-top @max-4xl:grid @max-4xl:grid-cols-[auto_minmax(0,1fr)] @max-4xl:items-start @max-4xl:gap-x-3 @max-4xl:gap-y-2 @max-4xl:px-4 @max-4xl:py-3 @max-4xl:[&_td]:p-0"
                      >
                        <td className="py-3 pr-1 pl-4 text-xs leading-5 text-secondary @max-4xl:col-span-2 @max-4xl:flex @max-4xl:flex-wrap @max-4xl:items-center @max-4xl:justify-between @max-4xl:gap-x-2">
                          <time
                            dateTime={item.created_at}
                            title={formatBeijingTime(item.created_at, "exact")}
                          >
                            {formatBeijingTime(item.created_at, precision)}
                          </time>
                          <p className="mt-0.5 text-xs">
                            <Reservation item={item} />
                          </p>
                        </td>
                        <td className="px-3 py-3 @max-4xl:col-span-2 @max-4xl:flex @max-4xl:flex-wrap @max-4xl:items-baseline @max-4xl:gap-x-2">
                          <p className="font-medium">
                            {providerNames[item.provider] ?? item.provider}
                          </p>
                          <p className="mt-0.5 text-xs text-muted">{item.model_id}</p>
                        </td>
                        <td data-task-cell="" className="px-3 py-3 @max-4xl:col-span-2">
                          <span className="sr-only @4xl:hidden">任务 </span>
                          <TaskCell item={item} />
                          {isBillingId(item.task_id) && item.live_started_at && (
                            <p className="mt-1 text-xs text-secondary">
                              开播 {formatBeijingTime(item.live_started_at, precision)}
                            </p>
                          )}
                        </td>
                        <td className="px-2 py-3">
                          <StatusBadge
                            className="whitespace-nowrap"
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
                        <td className="px-2 py-3 text-right tabular-nums">
                          <span className="text-muted @4xl:hidden">用量 </span>
                          {formatUsage(item.tokens, item.audio_seconds, precision)}
                        </td>
                        <td className="px-4 py-3 text-right tabular-nums @max-4xl:col-span-2">
                          <span className="text-muted @4xl:hidden">费用 </span>
                          {item.state === "settled" && item.actual_amount !== null ? (
                            <>
                              <span
                                title={formatMoney(item.actual_amount, item.currency, "exact")}
                                className="font-medium"
                              >
                                {formatMoney(item.actual_amount, item.currency, precision)}
                              </span>
                              {item.cost_sources?.map(({ source, amount }, _, sources) => (
                                <p key={source} className="mt-0.5 text-xs text-secondary">
                                  {costSourceLabels[source]}
                                  {sources.length > 1 && (
                                    <span className="block">
                                      {formatMoney(amount, item.currency, precision)}
                                    </span>
                                  )}
                                </p>
                              ))}
                            </>
                          ) : item.state === "unknown" ? (
                            "金额未确认"
                          ) : item.state === "released" ? (
                            "预留已释放"
                          ) : (
                            "尚未结算"
                          )}
                          {["reserved", "submitted", "unknown"].includes(item.state) && (
                            <p className="mt-0.5 text-xs text-muted">
                              预留上限{" "}
                              {formatMoney(item.estimated_amount, item.currency, precision)}
                            </p>
                          )}
                          {!unknown && item.state === "unknown" && (
                            <p className="mt-1 whitespace-normal text-xs text-warning">
                              {billingCheckAdvice}
                            </p>
                          )}
                          <div>
                            <BillEvidence item={item} />
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <EmptyState
                  compact
                  title={
                    source || clearable
                      ? "没有匹配的调用记录"
                      : unknown
                        ? "暂无待核实费用。"
                        : "暂无真实外部服务费用记录。"
                  }
                  action={
                    source ? (
                      <TaskReturn taskId={reservation ? originalTask : source} />
                    ) : clearable ? (
                      <Button
                        size="compact"
                        variant="ghost"
                        onClick={() => setFilters(initialUsageFilters)}
                      >
                        清除筛选
                      </Button>
                    ) : undefined
                  }
                />
              )}
            </div>
          )
        )}
        {!searching && records && (pagination.controls.count ?? 0) > 1 && (
          <div className="border-t border-border px-4 py-3">
            <Pagination {...pagination.controls} />
          </div>
        )}
      </section>
    </>
  );
}

export function BillingPage() {
  const [url, setUrl] = useSearchParams();
  const location = useLocation();
  const navigationState: unknown = location.state;
  const focus = billFocus(navigationState);
  const [advanced, setAdvanced] = useState(false);
  const scoped = url.has("task") || url.has("reservation");
  const tab = scoped
    ? "calls"
    : url.get("tab") === "unknown"
      ? "unknown"
      : url.get("tab") === "calls" || url.get("from") === "notice" || focus
        ? "calls"
        : "summary";
  const [precision, setPrecision] = useState<DisplayPrecision>("compact");
  const toggle = () => setPrecision(precision === "exact" ? "compact" : "exact");
  function choose(next: "calls" | "summary" | "unknown") {
    if (next === tab) return;
    setUrl(next === "summary" ? {} : { tab: next }, {
      replace: true,
      state: next === "summary" ? null : navigationState,
    });
  }
  const query = useQuery({
    queryKey: root,
    queryFn: ({ signal }) => loadExternalServices(signal),
    refetchInterval: 10000,
  });
  const data = useVisibleRecords(query);
  if (query.isPending) return <PanelLoading label="读取用量与费用" />;
  if (!data)
    return (
      <section className="surface-panel p-4">
        <ReadFailure
          name="用量与费用"
          message={query.error?.message}
          retry={() => {
            void query.refetch();
          }}
          retrying={query.isFetching}
        />
      </section>
    );
  return (
    <div className="@container space-y-4">
      {(query.isError || query.isPaused) && (
        <ReadFailure
          name="用量与费用"
          stale
          retry={() => void query.refetch()}
          retrying={query.isFetching}
        />
      )}
      {tab !== "summary" && (
        <SectionTitle title="用量与费用">
          <div className="flex flex-wrap gap-2">
            {tab === "unknown" ? (
              <Button variant="ghost" size="compact" onClick={() => choose("calls")}>
                调用明细
              </Button>
            ) : (
              !!data.unknown_calls && (
                <Button variant="ghost" size="compact" onClick={() => choose("unknown")}>
                  待核实费用
                </Button>
              )
            )}
            <Button variant="secondary" size="compact" onClick={() => choose("summary")}>
              返回费用概览
            </Button>
          </div>
        </SectionTitle>
      )}
      {tab === "summary" ? (
        <>
          <BillingSummary
            precision={precision}
            onToggle={toggle}
            data={data}
            fresh={query.isSuccess && !query.isPaused}
            showUnknown={() => choose("unknown")}
            showCalls={() => choose("calls")}
          />
          <CostComposition precision={precision} asOf={data.as_of} />
          <Disclosure
            title="更多统计"
            aside="按日期、模型或场次查看"
            open={advanced}
            onToggle={setAdvanced}
          >
            {advanced && <BillingAnalysis precision={precision} />}
          </Disclosure>
        </>
      ) : (
        <UsageRecords
          key={tab}
          data={data}
          unknown={tab === "unknown"}
          precision={precision}
          toggle={toggle}
        />
      )}
    </div>
  );
}
