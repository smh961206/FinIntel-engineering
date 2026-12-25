import type { Task } from "../api/tasks";
import { formatMoney } from "../lib/utils";
import { formatUsage } from "../lib/usage";

export function taskUsage(task: Task) {
  return task.context?.bills
    ?.map(({ tokens, audio_seconds }) => formatUsage(tokens, audio_seconds))
    .join(" / ");
}

export function billAmount(amount: string, currency: string, estimated: boolean) {
  return formatMoney(amount, currency) + (estimated ? "（含估算）" : "");
}

export function taskBill(task: Task) {
  return task.context?.bills
    ?.map(({ currency, amount, estimated, pending, unknown }) => {
      const parts: string[] = [];
      if (amount !== null) parts.push(billAmount(amount, currency, estimated));
      if (pending) parts.push("待结算");
      if (unknown) parts.push("待对账");
      return parts.join(" · ");
    })
    .join(" / ");
}
