import type { ApiSchemas } from "../api/client";
import type { Task } from "../api/tasks";
import { formatMoney, type DisplayPrecision } from "../lib/utils";
import { formatUsage } from "../lib/usage";

export function taskUsage(task: Task, precision: DisplayPrecision = "compact") {
  return task.context?.bills
    ?.map(({ tokens, audio_seconds }) => formatUsage(tokens, audio_seconds, precision))
    .join(" / ");
}

export const costSourceLabels = {
  manual_upper_bound: "人工按上限核账（估算）",
  estimated: "定价估算",
  reported: "按供应商报告用量计价",
  reconciled: "其他对账调整",
};

export function billAmount(
  amount: string,
  currency: string,
  estimated: boolean,
  sources?: ApiSchemas["CostSource"][],
  precision: DisplayPrecision = "compact",
) {
  const total = formatMoney(amount, currency, precision);
  if (!sources?.length) return total + (estimated ? "（含估算）" : "");
  const parts = sources.map(({ source, amount }) =>
    sources.length === 1
      ? costSourceLabels[source]
      : `${costSourceLabels[source]} ${formatMoney(amount, currency, precision)}`,
  );
  return [total, ...parts].join(" · ");
}

export function taskBill(task: Task, precision: DisplayPrecision = "compact") {
  return task.context?.bills
    ?.map(({ currency, amount, estimated, pending, unknown, cost_sources }) => {
      const parts: string[] = [];
      if (amount !== null)
        parts.push(billAmount(amount, currency, estimated, cost_sources, precision));
      if (pending) parts.push("待结算");
      if (unknown) parts.push("待对账");
      return parts.join(" · ");
    })
    .join(" / ");
}
