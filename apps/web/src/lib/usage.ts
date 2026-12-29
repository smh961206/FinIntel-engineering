import type { ApiSchemas } from "../api/client";

import type { DisplayPrecision } from "./utils";

const count = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 9 });

export function formatUsage(
  tokens?: number | null,
  audioSeconds?: string | null,
  precision: DisplayPrecision = "compact",
) {
  const parts: string[] = [];
  const raw = Number(audioSeconds);
  const audio = precision === "exact" ? raw : Math.round(raw * 10) / 10;
  if (tokens != null && (tokens > 0 || !raw)) parts.push(`${count.format(tokens)} Token`);
  if (raw > 0 && audio === 0) parts.push("音频 <0.1 秒");
  if (audio > 0) {
    const hours = Math.floor(audio / 3600);
    const minutes = Math.floor(audio / 60) % 60;
    const seconds = precision === "exact" ? audio % 60 : Math.round((audio % 60) * 10) / 10;
    const time = [
      hours ? `${hours} 小时` : "",
      minutes ? `${minutes} 分` : "",
      seconds ? `${count.format(seconds)} 秒` : "",
    ];
    parts.push(`音频 ${time.filter(Boolean).join(" ")}`);
  }
  return parts.join(" · ") || "—";
}

export function periodUsage(
  budget: ApiSchemas["Budget"],
  period: "day" | "month",
  precision: DisplayPrecision = "compact",
) {
  return formatUsage(budget[`${period}_tokens`], budget[`${period}_audio_seconds`], precision);
}
