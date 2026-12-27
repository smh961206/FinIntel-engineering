import type { ApiSchemas } from "../../api/client";
import { validDay } from "../../lib/beijingDay";

type Session = ApiSchemas["LiveSession"];
export const allOverviewLive = "/live?from=overview";

// 查询按平台发现时间划分自然日。结束日期包含当天，传给 API 时使用次日零点。
export function overviewRange(site: string, start: string, end: string) {
  if (
    (site !== "all" && site !== "douyin" && site !== "bilibili") ||
    typeof start !== "string" ||
    typeof end !== "string" ||
    (start && !validDay(start)) ||
    (end && !validDay(end)) ||
    (start && end && start > end)
  )
    return null;
  const platform: Session["platform"] | undefined = site === "all" ? undefined : site;
  const from = start ? Date.parse(start + "T00:00:00+08:00") : undefined;
  const to = end ? Date.parse(end + "T00:00:00+08:00") + 86400000 : undefined;
  const params = new URLSearchParams({ from: "overview" });
  if (platform) params.set("platform", platform);
  if (start) params.set("start", start);
  if (end) params.set("end", end);
  return {
    href: "/live?" + params.toString(),
    platform,
    start,
    end,
    limited: params.size > 1,
    query: {
      ...(platform && ({ platform } as const)),
      ...(from !== undefined && { from: new Date(from).toISOString() }),
      ...(to !== undefined && { to: new Date(to).toISOString() }),
    },
    matches(row: Session) {
      const time = Date.parse(row.detected_at);
      return (
        (!platform || row.platform === platform) &&
        (from === undefined || time >= from) &&
        (to === undefined || time < to)
      );
    },
  } as const;
}
export type OverviewRange = NonNullable<ReturnType<typeof overviewRange>>;

// undefined 表示普通目录；识别出损坏的来源时返回 null，禁止悄悄查询全部直播。
export function readOverviewRange(params: URLSearchParams) {
  if (!["from", "platform", "start", "end", "refined"].some((key) => params.has(key)))
    return undefined;
  if (
    params.get("from") !== "overview" ||
    new Set(params.keys()).size !== params.size ||
    (params.has("refined") && params.get("refined") !== "1")
  )
    return null;
  for (const [key, value] of params) {
    if (!["from", "platform", "start", "end", "refined"].includes(key) || !value || value === "all")
      return null;
  }
  return overviewRange(
    params.get("platform") ?? "all",
    params.get("start") ?? "",
    params.get("end") ?? "",
  );
}

// 每个来源只记最后一次选择，限制历史长度。旧版只保存单份快照。
export function rangeSnapshots<T extends { source?: string }>(
  saved: T | T[] | null,
  source: string | undefined,
) {
  const entries = (Array.isArray(saved) ? saved : [saved]).filter(
    (item): item is T => !!item && typeof item === "object",
  );
  return {
    current: entries.find((item) => item.source === source),
    save(next: T) {
      return [next, ...entries.filter((item) => item.source !== source)].slice(0, 10);
    },
  };
}
