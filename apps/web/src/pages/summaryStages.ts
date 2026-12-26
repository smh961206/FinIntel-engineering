import { profileLabels } from "./summaryProfiles";

export const phases = ["综述", "补充", "详述"] as const;
export const stageOptions = ["全文", "分章", ...phases].map((name) => [name, name] as const);

const markers = [...phases, "分章", "输出"];
export function summaryStage(body: string, stage: string) {
  const matches = [...body.matchAll(/^【(综述|补充|详述|分章|输出)】[ \t]*\r?$/gm)];
  if (matches.length !== markers.length || matches.some((m, i) => m[1] !== markers[i])) return null;
  const i = markers.indexOf(stage);
  const start = matches[i],
    end = matches[i + 1];
  if (!start || !end) return null;
  const from = start.index + start[0].length + 1;
  const to = end.index - 1;
  return {
    text: body.slice(from, to),
    replace: (value: string) => body.slice(0, from) + value + body.slice(to),
  };
}

// 旧发布版只在用户主动转换时生成可编辑副本，原文与版本保持不变。
export function splitLegacySummary(body: string) {
  const lines = ["- 综述：", "- 补充：", "- 详述：", "- 未提供 edition", "只输出符合 report"];
  const offsets = lines.map((line) => body.indexOf("\n" + line));
  if (
    body.includes("【综述】") ||
    !body.includes("专题版 v1.2") ||
    offsets.some((n, i) => n < 0 || n <= (offsets[i - 1] ?? -1))
  )
    return null;
  return offsets.reduceRight(
    (text, n, i) => text.slice(0, n) + "\n【" + String(markers[i]) + "】" + text.slice(n),
    body,
  );
}

// 分章没有 edition。只识别已提供的原始输入，禁止把展示名写入样本。
export function chapterReplay(payload: Record<string, unknown> | null) {
  if (!payload || "edition" in payload) return "";
  const { content_meta: meta, timeline } = payload;
  if (!Array.isArray(timeline) || !timeline.length) return "";
  if (
    !timeline.every(
      (row: unknown) =>
        row &&
        typeof row === "object" &&
        "anchor_refs" in row &&
        Array.isArray(row.anchor_refs) &&
        row.anchor_refs.length > 0,
    )
  )
    return "";
  const page =
    (meta !== null &&
      typeof meta === "object" &&
      "anchor_coverage" in meta &&
      meta.anchor_coverage === "all-v1") ||
    timeline.some((row: { heading?: unknown }) => row.heading === "最终逐字稿窗口");
  return page ? profileLabels.chapter_page : profileLabels.chapter_merge;
}
