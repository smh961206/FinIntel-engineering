import type { ApiSchemas } from "../api/client";
import { periodUsage } from "../lib/usage";
import { formatMoney, type DisplayPrecision } from "../lib/utils";

export function UsageTotals({
  budget,
  precision = "compact",
}: {
  budget: ApiSchemas["Budget"];
  precision?: DisplayPrecision;
}) {
  return (
    <>
      <dl className="grid gap-4 px-4 py-4 sm:grid-cols-2">
        {(["day", "month"] as const).map((period) => (
          <div
            key={period}
            className="min-w-0 tabular-nums sm:last:border-l sm:last:border-border sm:last:pl-4"
          >
            <dt className="text-xs leading-5 text-secondary">
              {period === "day" ? "今日费用" : "本月费用"}
            </dt>
            <dd
              title={formatMoney(budget[`${period}_spent`], budget.currency, "exact")}
              className="mt-1 text-2xl font-semibold text-ink"
            >
              {formatMoney(budget[`${period}_spent`], budget.currency, precision)}
            </dd>
            <dd className="mt-1 text-xs leading-5 text-secondary">
              用量 {periodUsage(budget, period, precision)}
            </dd>
          </div>
        ))}
      </dl>
      <p className="border-t border-border px-4 py-3 text-xs leading-5 text-secondary">
        按北京时间的结算日期统计，含估算费用；待对账不计入。结算日期可能与调用日期不同。
      </p>
    </>
  );
}
