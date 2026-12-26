const RAIL_TOPIC_LABEL_MAX = 15;
const CLAUSE_SEPARATOR = /[；;，,。！？|｜]|…+|\.{3,}/u;
const OPENING_TO_CLOSING: Record<string, string> = {
  "（": "）",
  "(": ")",
  "【": "】",
  "[": "]",
  "《": "》",
};

function withoutUnclosedSuffix(text: string): string {
  const stack: { index: number; closing: string }[] = [];
  for (let index = 0; index < text.length; index += 1) {
    const char = text.charAt(index);
    const closing = OPENING_TO_CLOSING[char];
    if (closing) {
      stack.push({ index, closing });
    } else if (stack.length > 0 && char === stack.at(-1)?.closing) {
      stack.pop();
    }
  }
  const first = stack[0];
  if (!first) return text;
  return text.slice(0, first.index).replace(/[ ：:、，,；;-]+$/u, "");
}

export function railTopicLabel(heading: string): string {
  const clean = heading.replace(/\s+/g, " ").trim();
  if (!clean) return "";
  // 历史标题可能由主题名和多个论据组成。展示时统一只保留主题名，
  // 最多十五个字符且不使用省略号。复制保留阅读版的完整标题。
  const colon = clean.search(/[：:]/);
  const prefix =
    colon > 0
      ? (withoutUnclosedSuffix(clean.slice(0, colon).trim()).split(CLAUSE_SEPARATOR)[0]?.trim() ??
        "")
      : "";
  const chars = Array.from(prefix);
  if (chars.length >= 2 && chars.length <= RAIL_TOPIC_LABEL_MAX) return prefix;
  const clause = withoutUnclosedSuffix(clean.split(CLAUSE_SEPARATOR)[0]?.trim() ?? "");
  if (!clause) return "";
  const text = Array.from(clause);
  return text.length > RAIL_TOPIC_LABEL_MAX
    ? withoutUnclosedSuffix(text.slice(0, RAIL_TOPIC_LABEL_MAX).join("")).trim()
    : clause;
}
