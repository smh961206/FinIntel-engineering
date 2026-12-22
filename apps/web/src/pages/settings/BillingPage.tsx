import { DateRangePicker } from "../../components/ui/date-range-picker";
import { SearchInput } from "../../components/ui/search-input";
import { useDebouncedValue } from "../../lib/useDebouncedValue";
import { EmptyState } from "../../components/states";
import { PanelTitle } from "../../components/PanelHeader";
import { measureToolbar } from "../../lib/stickyOffset";
import { Pagination } from "../../components/Pagination";
import { useCursorPagination } from "../../lib/usePagination";
import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, RefreshCw, Wallet } from "lucide-react";
import { Link } from "react-router-dom";
import {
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
import { formatBeijingTime } from "../../lib/utils";
import { useTabState } from "../../stores/tabState";
import { taskKinds } from "../taskPresentation";

const root = ["external-services"] as const;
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
const initialUsageFilters = {
  dates: { from: "", to: "" },
  search: "",
  provider: "",
  kind: "",
  state: "" as NonNullable<UsageQuery["state"]> | "",
};

function taskLabel(kind: string | null) {
  if (!kind) return null;
  return taskKinds[kind] ?? kind;
}

function UsageSummary({ budget }: { budget: ExternalServicesState["budget"] }) {
  return (
    <section aria-label="调用账单" className="surface-panel overflow-clip">
      <PanelTitle icon={Wallet} title="调用账单" />
      <div className="grid gap-4 px-4 py-4 sm:grid-cols-2">
        <div>
          <p className="text-xs text-secondary">今日入账</p>
          <p className="mt-1 text-2xl font-semibold tabular-nums text-ink">
            {budget.day_spent}{" "}
            <span className="text-sm font-medium text-secondary">{budget.currency}</span>
          </p>
        </div>
        <div>
          <p className="text-xs text-secondary">本月入账</p>
          <p className="mt-1 text-2xl font-semibold tabular-nums text-ink">
            {budget.month_spent}{" "}
            <span className="text-sm font-medium text-secondary">{budget.currency}</span>
          </p>
        </div>
      </div>
      <p className="border-t border-border px-4 py-3 text-xs leading-5 text-secondary">
        按北京时间统计真实服务的入账金额，含估算费用。待对账记录暂不计入。入账时间可能与调用日不同。
      </p>
    </section>
  );
}

function TaskCell({ item }: { item: ServiceUsage }) {
  const label = taskLabel(item.task_kind);
  const subject = [item.content_title, item.creator_name].filter(Boolean).join(" · ");
  const summary = [label, subject].filter(Boolean).join(" · ");
  if (item.task_id) {
    return (
      <Link
        to={`/tasks/${item.task_id}`}
        title={[summary || "查看任务", item.task_id].join(" · ")}
        className="block min-w-0 hover:underline focus-visible:outline-accent"
      >
        <span className="block truncate font-medium text-accent">{label ?? "查看任务"}</span>
        {subject ? (
          <span className="mt-0.5 block truncate text-xs text-secondary">{subject}</span>
        ) : null}
        <span className="mt-0.5 block truncate font-mono text-xs tabular-nums text-muted">
          #{item.task_id.slice(0, 8)}
        </span>
      </Link>
    );
  }
  return <span className="text-secondary">{label ?? "未关联任务"}</span>;
}

function UsageRecords({ data }: { data: ExternalServicesState }) {
  const client = useQueryClient();
  const [filters, setFilters] = useTabState("services.usage.filters", initialUsageFilters);
  const { dates, search, provider, kind, state } = filters;
  const q = useDebouncedValue(search.trim());
  const params: UsageQuery = {
    ...(q && { q }),
    ...(dates.from && { date_from: dates.from }),
    ...(dates.to && { date_to: dates.to }),
    ...(provider && { provider }),
    ...(kind && { task_kind: kind }),
    ...(state && { state }),
  };
  const filtered = Object.keys(params).length > 0;
  const size = 10;
  const usage = useInfiniteQuery({
    queryKey: [...root, "usage", params],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      loadServiceUsage({ ...params, limit: size, ...(pageParam && { cursor: pageParam }) }, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const pagination = useCursorPagination(
    "services.usage.page",
    JSON.stringify(params),
    usage,
    size,
  );
  const rows = usage.data?.pages[pagination.page]?.items ?? [];
  const searching = q !== search.trim();
  const providers = [
    ...new Set([...data.providers.map((item) => item.provider), ...(provider ? [provider] : [])]),
  ];
  return (
    <section aria-label="调用记录" className="surface-panel relative overflow-clip">
      <PanelTitle
        icon={Activity}
        title="调用记录"
        summary={
          usage.data ? (
            <span className="text-xs tabular-nums text-secondary">
              共 {usage.data.pages[0]?.total_count ?? 0} 笔
            </span>
          ) : null
        }
      />
      <div ref={measureToolbar} className="list-toolbar grid gap-2">
        <div className="grid min-w-0 gap-2 @2xl:flex @2xl:items-center">
          <SearchInput
            label="搜索调用记录"
            placeholder="搜索服务、模型、任务、直播标题或博主"
            maxLength={120}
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
            <option value="">全部任务类型</option>
            {Object.entries(taskKinds).map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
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
          <Select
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
          <div className="col-span-2 flex items-center justify-end gap-2 @md:col-span-3">
            {(filtered || search) && (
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
        按调用时间倒序显示，日期以北京时间为准。预留为调用前估算，入账金额可能含估算费用，待对账表示费用尚未确认。有关联任务时可打开任务详情。
      </p>
      {usage.isError && !usage.isFetchNextPageError && (
        <div className="px-4 py-3">
          <ReadFailure
            name="调用记录"
            stale={!!usage.data}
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
        usage.data && (
          <div className="[overflow-wrap:anywhere]">
            {rows.length ? (
              <table aria-label="调用记录" className="data-table w-full text-left @max-2xl:block">
                <thead className="column-heading bg-surface-muted text-xs text-secondary @max-2xl:sr-only">
                  <tr>
                    <th className="px-4 py-3">时间</th>
                    <th className="px-3 py-3">服务</th>
                    <th className="px-3 py-3">任务</th>
                    <th className="px-3 py-3">博主</th>
                    <th className="px-3 py-3">状态</th>
                    <th className="px-3 py-3 text-right">预留</th>
                    <th className="px-4 py-3 text-right">入账金额</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border @max-2xl:block [&_tr:hover]:bg-surface-muted/40">
                  {rows.map((item) => (
                    <tr
                      key={item.reservation_id}
                      className="@max-2xl:grid @max-2xl:grid-cols-2 @max-2xl:gap-x-3 @max-2xl:px-4 @max-2xl:py-3"
                    >
                      <td className="px-4 py-3 text-muted @max-2xl:col-span-2 @max-2xl:px-0 @max-2xl:pb-1">
                        {formatBeijingTime(item.created_at)}
                      </td>
                      <td className="px-3 py-3 @max-2xl:col-span-2 @max-2xl:px-0">
                        <p className="font-medium">
                          {providerNames[item.provider] ?? item.provider}
                        </p>
                        <p className="mt-0.5 text-xs text-muted">{item.model_id}</p>
                      </td>
                      <td className="px-3 py-3 @max-2xl:px-0">
                        <span className="text-muted @2xl:hidden">任务 </span>
                        <TaskCell item={item} />
                      </td>
                      <td className="px-3 py-3 @max-2xl:px-0">
                        <span className="text-muted @2xl:hidden">博主 </span>
                        {item.creator_name ?? "—"}
                      </td>
                      <td className="px-3 py-3 @max-2xl:px-0">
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
                      <td className="px-3 py-3 text-right tabular-nums @max-2xl:px-0 @max-2xl:text-left">
                        <span className="text-muted @2xl:hidden">预留 </span>
                        {item.estimated_amount} {item.currency}
                      </td>
                      <td className="px-4 py-3 text-right tabular-nums @max-2xl:px-0 @max-2xl:text-left">
                        <span className="text-muted @2xl:hidden">入账 </span>
                        {item.actual_amount ?? "—"} {item.currency}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <EmptyState
                compact
                title={filtered ? "没有匹配的调用记录" : "暂无真实外部服务费用记录。"}
                action={
                  filtered || search ? (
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
      {!searching && usage.data && (pagination.controls.count ?? 0) > 1 && (
        <div className="border-t border-border px-4 py-3">
          <Pagination {...pagination.controls} />
        </div>
      )}
    </section>
  );
}

export function BillingPage() {
  const query = useQuery({
    queryKey: root,
    queryFn: ({ signal }) => loadExternalServices(signal),
    refetchInterval: 30000,
  });
  if (query.isPending) return <PanelLoading label="读取调用账单" />;
  if (!query.data)
    return (
      <section className="surface-panel p-4">
        <ReadFailure
          name="调用账单"
          message={query.error.message}
          retry={() => {
            void query.refetch();
          }}
          retrying={query.isFetching}
        />
      </section>
    );
  return (
    <div className="@container space-y-4">
      <UsageSummary budget={query.data.budget} />
      <UsageRecords data={query.data} />
    </div>
  );
}
