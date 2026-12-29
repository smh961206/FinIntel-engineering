// 只比较经格式校验的非负金额。账单和价格仍由后端按冻结版本计算。
export function moneyUnits(value: string): bigint {
  const [whole = "0", fraction = ""] = value.split(".");
  return BigInt(whole) * 100_000_000n + BigInt(fraction.padEnd(8, "0") || "0");
}
