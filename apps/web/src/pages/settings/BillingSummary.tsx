import { cacheUsage, usagePurposes } from "./billUsage";
import { BillingAlerts } from "./BillingAlerts";
import type { ApiSchemas } from "../../api/client";
import type { ExternalServicesState, UsageQuery } from "../../api/externalServices";
import { SectionTitle } from "./SettingsUi";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Select } from "../../components/ui/select";
import { UsageTotals } from "../../components/UsageTotals";
import { formatBeijingTime, formatMoney, type DisplayPrecision } from "../../lib/utils";
import { formatUsage } from "../../lib/usage";
import { costSourceLabels } from "../taskBill";
import { taskTitle } from "../taskPresentation";

type Total = ApiSchemas["ExternalUsageTotal"];
export type Grouping = NonNullable<UsageQuery["group_by"]> | "";
export function BillingSummary({
  data,
  showUnknown,
  showCalls,
  fresh,
  precision,
  onToggle,
}: {
  precision: DisplayPrecision;
  onToggle: () => void;
  data: ExternalServicesState;
  fresh: boolean;
  showUnknown: () => void;
  showCalls: () => void;
}) {
  const unknown = data.unknown_calls;
  return (
    <section aria-label="用量与费用" className="space-y-4">
      {data.settlements && data.as_of ? (
        <BillingAlerts data={data} fresh={fresh} />
      ) : (
        <SectionTitle title="用量与费用" />
      )}
      <div className="surface-panel overflow-clip">
        <UsageTotals
          precision={precision}
          foldSources
          budget={data.budget}
          settlements={data.settlements}
          asOf={data.as_of}
        />
        {(unknown !== 0 || data.pending_calls !== 0) && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-t border-border px-4 py-3">
            {unknown !== 0 && (
              <StatusBadge tone={unknown ? "warning" : "neutral"}>
                {unknown == null ? "待对账笔数未知" : "待对账 " + String(unknown) + " 笔"}
              </StatusBadge>
            )}
            {data.pending_calls !== 0 && (
              <span className="text-xs text-secondary">
                {data.pending_calls == null
                  ? "在途笔数未知"
                  : "在途 " + String(data.pending_calls) + " 笔"}
              </span>
            )}
            <span className="text-xs text-secondary">全部日期，未计入已结算金额</span>
            {!!unknown && (
              <Button
                size="compact"
                variant="ghost"
                className="ml-auto text-accent"
                onClick={showUnknown}
              >
                查看待核实费用
              </Button>
            )}
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-1 border-t border-border px-3 py-2">
          <span className="pl-1 text-xs text-secondary">
            {data.as_of
              ? "截至 " + formatBeijingTime(data.as_of, precision) + "（北京时间）"
              : "统计时间未返回"}
          </span>
          <div className="ml-auto flex items-center gap-1">
            <Button
              title="切换金额精度和计价来源"
              size="compact"
              variant="ghost"
              aria-pressed={precision === "exact"}
              onClick={onToggle}
            >
              {precision === "exact" ? "简洁显示" : "查看精确值"}
            </Button>
            <Button size="compact" variant="ghost" className="text-accent" onClick={showCalls}>
              调用明细
            </Button>
          </div>
        </div>
      </div>
    </section>
  );
}

function groupLabel(row: Total, group: Grouping) {
  const name = row.group_name;
  if (!name) return "归属未确认";
  if (group === "day") return name;
  if (group === "stage") return taskTitle(name);
  if (group === "attempt") return name === "first" ? "首次尝试" : "重试";
  if (group === "model") return [row.group_id, name].filter(Boolean).join(" · ");
  return row.group_id ? name + " · #" + row.group_id.slice(0, 8) : name;
}

function AmountRow({
  row,
  grouping,
  precision,
}: {
  row: Total;
  grouping?: Grouping;
  precision: DisplayPrecision;
}) {
  const hourly = row.audio_hourly_cost;
  const usage = formatUsage(row.tokens, row.audio_seconds, precision);
  const cached = row.cache_hit_tokens != null || row.cache_miss_tokens != null;
  return (
    <div className="min-w-0 space-y-1 py-2 text-xs leading-5 wrap-anywhere text-secondary">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span className="font-medium text-ink">
          {grouping && groupLabel(row, grouping) + " · "}
          {usagePurposes[row.purpose]} · {row.currency}
        </span>
        <span className="text-sm font-semibold text-ink tabular-nums">
          {row.amount == null ? "暂无已结算金额" : formatMoney(row.amount, row.currency, precision)}
        </span>
      </div>
      <p>
        共 {row.calls} 笔 · 已结算 {row.settled} 笔
        {row.pending > 0 && " · 在途 " + String(row.pending) + " 笔"}
        {row.unknown > 0 && <span className="text-warning"> · 待对账 {row.unknown} 笔</span>}
        {usage !== "—" && " · " + usage}
      </p>
      {row.cost_sources.length > 0 && (
        <p>
          {row.cost_sources
            .map(
              (source) =>
                costSourceLabels[source.source] +
                " " +
                formatMoney(source.amount, row.currency, precision),
            )
            .join(" · ")}
        </p>
      )}
      {cached && <p>{cacheUsage(row.cache_hit_tokens, row.cache_miss_tokens)}</p>}
      {grouping === "content" &&
        row.purpose === "business" &&
        (hourly ? (
          <p>
            每有效音频小时 {formatMoney(hourly.amount, row.currency, precision)} · 整场报告 V
            {hourly.report_revision} · {formatUsage(null, hourly.audio_seconds, precision)}
            {hourly.partial && " · 材料不完整"}
          </p>
        ) : (
          <p>
            {row.pending || row.unknown
              ? "尚有未结算调用，暂不折算每小时费用。"
              : "缺少整场有效音频或已结算金额，无法折算每小时费用。"}
          </p>
        ))}
    </div>
  );
}

export function UsageBreakdown({
  page,
  grouping,
  onChange,
  precision,
}: {
  precision: DisplayPrecision;
  page: ApiSchemas["ExternalServiceUsagePage"] | undefined;
  grouping: Grouping;
  onChange: (next: Grouping) => void;
}) {
  return (
    <div
      className="mx-4 mt-3 rounded-lg border border-border px-3"
      aria-label="费用构成"
      role="region"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border py-2">
        <h3 className="text-sm font-medium">筛选范围合计</h3>
        <Select
          aria-label="费用分组"
          value={grouping}
          onChange={(event) => onChange(event.target.value as Grouping)}
        >
          <option value="">按用途汇总</option>
          <option value="day">按日趋势</option>
          <option value="model">按模型</option>
          <option value="creator">按博主</option>
          <option value="content">按场次或作品</option>
          <option value="stage">按任务类型</option>
          <option value="attempt">首次与重试</option>
        </Select>
      </div>
      <div className="divide-y divide-border">
        {page && !page.totals?.length && (
          <p className="py-2 text-xs text-secondary">
            {page.total_count ? "当前服务未提供全量统计，不能按本页估算。" : "没有匹配的费用。"}
          </p>
        )}
        {page?.totals?.map((row) => (
          <AmountRow precision={precision} key={row.purpose + row.currency} row={row} />
        ))}
      </div>
      {grouping === "content" && (
        <p className="border-t border-border py-2 text-xs leading-5 text-secondary">
          每小时费用按本次筛选的已结算业务金额，除以当前整场报告冻结的有效音频小时。重叠和缺口已扣除，重试不重复计算时长。
        </p>
      )}
      {grouping === "day" && page?.groups?.length ? (
        <div className="space-y-2 border-t border-border py-3">
          <p className="text-xs text-secondary">
            每日已结算金额 · 各币种和用途独立比较，仅列有记录的日期
          </p>
          {page.groups.map((row) => {
            const max = Math.max(
              0,
              ...(page.groups ?? [])
                .filter((other) => other.currency === row.currency && other.purpose === row.purpose)
                .map((other) => Number(other.amount)),
            );
            return (
              <div
                className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 text-xs"
                key={JSON.stringify([row.purpose, row.currency, row.group_id])}
              >
                <span>
                  {groupLabel(row, "day")} · {usagePurposes[row.purpose]} · {row.currency}
                </span>
                <span className="tabular-nums">
                  {row.amount === null
                    ? "暂无已结算金额"
                    : formatMoney(row.amount, row.currency, precision)}
                </span>
                {row.amount !== null && max > 0 && (
                  <div
                    aria-hidden
                    className="col-span-2 h-1.5 overflow-hidden rounded-full bg-surface-muted"
                  >
                    <div
                      className="h-full rounded-full bg-accent"
                      style={{ width: String((Math.max(0, Number(row.amount)) / max) * 100) + "%" }}
                    />
                  </div>
                )}
              </div>
            );
          })}
          {page.groups_truncated && (
            <p className="text-xs text-secondary">
              仅展示最近 30 组。合计包含全部匹配项，可缩小范围查看。
            </p>
          )}
        </div>
      ) : (
        grouping &&
        page &&
        page.total_count > 0 && (
          <div className="app-scrollbar max-h-80 divide-y divide-border overflow-y-auto border-t border-border">
            {page.groups?.length ? (
              page.groups.map((row) => (
                <AmountRow
                  precision={precision}
                  key={JSON.stringify([row.purpose, row.currency, row.group_id, row.group_name])}
                  row={row}
                  grouping={grouping}
                />
              ))
            ) : (
              <p className="py-2 text-xs text-secondary">未取得分组结果。</p>
            )}
            {page.groups_truncated && (
              <p className="py-2 text-xs text-secondary">
                {grouping === "day"
                  ? "仅展示最近 30 组，按调用日期倒序。"
                  : "仅展示前 30 组，按币种、金额排序。"}
                合计包含全部匹配项，可缩小范围查看。
              </p>
            )}
          </div>
        )
      )}
    </div>
  );
}
