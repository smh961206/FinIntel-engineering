import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

export function newIdempotencyKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  // 局域网 HTTP 下浏览器仍提供 getRandomValues。
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = ((bytes[6] ?? 0) & 0x0f) | 0x40;
  bytes[8] = ((bytes[8] ?? 0) & 0x3f) | 0x80;
  return Array.from(
    bytes,
    (byte, i) => ([4, 6, 8, 10].includes(i) ? "-" : "") + byte.toString(16).padStart(2, "0"),
  ).join("");
}

export function compareDecimalStrings(left: string, right: string): number {
  if (!/^\d+$/.test(left) || !/^\d+$/.test(right)) {
    throw new Error("event IDs must be unsigned decimal strings");
  }
  const normalizedLeft = left.replace(/^0+(?=\d)/, "");
  const normalizedRight = right.replace(/^0+(?=\d)/, "");
  if (normalizedLeft.length !== normalizedRight.length) {
    return normalizedLeft.length < normalizedRight.length ? -1 : 1;
  }
  if (normalizedLeft === normalizedRight) {
    return 0;
  }
  return normalizedLeft < normalizedRight ? -1 : 1;
}

export type DisplayPrecision = "compact" | "exact";

export function formatMoney(
  amount: string,
  currency: string,
  precision: DisplayPrecision = "compact",
): string {
  const negative = amount.startsWith("-");
  const raw = negative ? amount.slice(1) : amount;
  if (!/^\d+(\.\d+)?$/.test(raw)) return `${amount} ${currency}`;
  const [wholePart = "0", fraction = ""] = raw.split(".");
  let whole = wholePart.replace(/^0+(?=\d)/, "") || "0";
  let digits = fraction;
  if (precision === "compact") {
    // 用十进制数字进位，避免将账单字符串转换成浮点数。
    const places = whole === "0" && fraction.startsWith("0") ? 4 : 2;
    if (places === 4 && /^0000\d*[1-9]/.test(fraction)) {
      const limit = formatMoney(negative ? "-0.0001" : "0.0001", currency, "exact");
      return (negative ? ">" : "<") + limit;
    }
    if (fraction.length > places) {
      const units = BigInt(whole + fraction.slice(0, places));
      const rounded = String(units + (fraction.charAt(places) >= "5" ? 1n : 0n)).padStart(
        places + 1,
        "0",
      );
      whole = rounded.slice(0, -places);
      digits = rounded.slice(-places);
    }
  }
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const decimals = digits.replace(/0+$/, "").padEnd(2, "0");
  const value = `${grouped}.${decimals}`;
  const signed = negative && value !== "0.00" ? `-${value}` : value;
  return currency === "CNY" ? `¥${signed}` : `${signed} ${currency}`;
}

const beijingTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

export function formatBeijingTime(value: string, precision: DisplayPrecision = "compact"): string {
  const full = beijingTime.format(new Date(value));
  return precision === "exact" ? full : full.slice(0, -3);
}

export function formatBeijingClock(value: Date): string {
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(value);
}

export function formatBytes(value: number): string {
  if (!Number.isFinite(value) || value < 0) {
    return "未知";
  }
  if (value < 1024) {
    return `${value.toFixed(0)} B`;
  }
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let scaled = value;
  let unitIndex = -1;
  while (scaled >= 1024 && unitIndex < units.length - 1) {
    scaled /= 1024;
    unitIndex += 1;
  }
  return `${scaled.toFixed(1)} ${units[unitIndex] ?? "B"}`;
}
