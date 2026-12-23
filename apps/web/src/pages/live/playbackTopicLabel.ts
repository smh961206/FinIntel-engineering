const RAIL_TOPIC_LABEL_MAX = 16;

export function railTopicLabel(heading: string): string {
  const clean = heading.replace(/\s+/g, " ").trim();
  if (!clean) return "";
  // 完整标题可能由主题名和多个论据组成。进度条只展示主题名，避免截在
  // 半句话中间；时间轴正文仍使用原始完整标题。
  const colon = clean.search(/[：:]/);
  const prefix = colon > 0 ? clean.slice(0, colon).trim() : "";
  const chars = Array.from(prefix);
  if (chars.length >= 2 && chars.length <= RAIL_TOPIC_LABEL_MAX) return prefix;
  const clause = clean.split(/[；;，,。！？|｜]/)[0]?.trim() || clean;
  const text = Array.from(clause);
  return text.length > RAIL_TOPIC_LABEL_MAX
    ? text.slice(0, RAIL_TOPIC_LABEL_MAX - 1).join("") + "…"
    : clause;
}
