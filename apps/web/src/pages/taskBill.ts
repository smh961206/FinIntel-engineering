import type { Task } from "../api/tasks";

export function billAmount(amount: string, currency: string, estimated: boolean) {
  const [whole = "0", fraction = ""] = amount.split(".");
  const value = whole + "." + fraction.replace(/0+$/, "").padEnd(2, "0");
  return value + " " + currency + (estimated ? "（含估算）" : "");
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
