import type { ApiSchemas } from "../api/client";

const count = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 9 });

export function formatUsage(tokens?: number | null, audioSeconds?: string | null) {
  const parts: string[] = [];
  const audio = Number(audioSeconds);
  if (tokens != null && (tokens > 0 || !audio)) parts.push(`${count.format(tokens)} Token`);
  if (audio > 0) {
    const hours = Math.floor(audio / 3600);
    const minutes = Math.floor(audio / 60) % 60;
    const seconds = audio % 60;
    const time = [
      hours ? `${hours} 小时` : "",
      minutes ? `${minutes} 分` : "",
      seconds ? `${count.format(seconds)} 秒` : "",
    ];
    parts.push(`音频 ${time.filter(Boolean).join(" ")}`);
  }
  return parts.join(" · ") || "—";
}

export function periodUsage(budget: ApiSchemas["Budget"], period: "day" | "month") {
  return formatUsage(budget[`${period}_tokens`], budget[`${period}_audio_seconds`]);
}
