import type { ApiSchemas } from "../api/client";
import { formatUsage, periodUsage } from "../lib/usage";
import { formatBeijingTime, formatMoney, type DisplayPrecision } from "../lib/utils";
import { costSourceLabels } from "../pages/taskBill";

export function UsageTotals({
  budget,
  precision = "compact",
  settlements,
  asOf,
  foldSources = false,
}: {
  budget: ApiSchemas["Budget"];
  precision?: DisplayPrecision;
  settlements?: ApiSchemas["ExternalSettlementPeriod"][] | undefined;
  asOf?: string | undefined;
  foldSources?: boolean;
}) {
  const date = asOf ? formatBeijingTime(asOf).split(" ")[0] : null;
  return (
    <>
      <dl className="grid gap-4 px-4 py-4 sm:grid-cols-2">
        {(["day", "month"] as const).map((period) => {
          const entries = settlements?.filter((row) => row.period === period);
          return (
            <div
              key={period}
              className="min-w-0 tabular-nums sm:last:border-l sm:last:border-border sm:last:pl-4"
            >
              <dt className="flex flex-wrap items-center gap-x-2 text-xs leading-5 text-secondary">
                <span>{period === "day" ? "今日费用" : "本月费用"}</span>
                {date && <span>已结算 · {period === "day" ? date : date.slice(0, 7)}</span>}
              </dt>
              {entries?.length ? (
                entries.map((row) => (
                  <dd
                    key={row.currency}
                    className="mt-1 min-w-0 space-y-1 text-xs leading-5 wrap-anywhere text-secondary"
                  >
                    <p
                      title={formatMoney(row.amount, row.currency, "exact")}
                      className="text-2xl font-semibold text-ink"
                    >
                      {formatMoney(row.amount, row.currency, precision)}
                    </p>
                    <p>用量 {formatUsage(row.tokens, row.audio_seconds, precision)}</p>
                    {(!foldSources || precision === "exact") &&
                      row.cost_sources.map(({ source, amount }) => (
                        <p key={source}>
                          {costSourceLabels[source]} {formatMoney(amount, row.currency, precision)}
                        </p>
                      ))}
                  </dd>
                ))
              ) : (
                <>
                  <dd
                    title={formatMoney(
                      budget[period === "day" ? "day_spent" : "month_spent"],
                      budget.currency,
                      "exact",
                    )}
                    className="mt-1 text-2xl font-semibold wrap-anywhere text-ink"
                  >
                    {formatMoney(
                      budget[period === "day" ? "day_spent" : "month_spent"],
                      budget.currency,
                      precision,
                    )}
                  </dd>
                  <dd className="mt-1 text-xs leading-5 text-secondary">
                    用量 {periodUsage(budget, period, precision)}
                  </dd>
                </>
              )}
            </div>
          );
        })}
      </dl>
      <p className="px-4 pb-3 text-xs leading-5 text-secondary">
        {foldSources && precision === "compact" && settlements
          ? "按入账日统计，含估算和真实评测，非供应商实扣。"
          : settlements
            ? "按北京时间入账日统计，含估算和真实评测。排除模拟调用、预留和待对账金额。已结算金额不代表实际扣款。"
            : "按北京时间的结算日期统计，含估算费用，待对账不计入。结算日期可能与调用日期不同。"}
      </p>
    </>
  );
}
