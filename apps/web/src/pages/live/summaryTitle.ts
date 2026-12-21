import type { ApiSchemas } from "../../api/client";

type Summary = ApiSchemas["LiveTranscriptSummary"];

function topic(value: string) {
  const text = value
    .replace(/^#+\s*/, "")
    .replace(/^分章补充\s*·\s*/, "")
    .trim();
  return /^(?:(?:整场|本场)?(?:直播)?(?:总结|回顾|摘要)(?:\s*[·・]\s*分章汇编)?|总结标题|核心摘要|待核对主题|开场|收尾|结束语|问答|观点|近况|分章汇编)$/.test(
    text,
  )
    ? ""
    : text;
}

// 旧汇编没有独立标题。只摘录已发布主题，避免拼接数字、引语或改写原有判断。
export function summaryTitle({ title, sections, brief }: Summary) {
  const existing = topic(title.trim());
  if (existing) return existing;

  const headings = [...new Set(sections.map((block) => topic(block.heading)).filter(Boolean))];
  if (!headings.length) {
    const source =
      [brief.text, ...sections.map((block) => block.text)].map(topic).find(Boolean) ?? "";
    return (
      source
        .split(/[。！？\n]/u)
        .find(Boolean)
        ?.trim() || source
    );
  }
  if (headings.length === 1) return headings[0] ?? "";

  // 以跨章节复现的相邻汉字识别共同话题。同一章节重复提及只计一次。
  const phrases = headings
    .flatMap((heading, index) =>
      (/^[\p{Script=Han}、]+$/u.test(heading) ? heading.split(/[与、]/u) : [heading])
        .map((part) => part.replace(/(?:话题开场|闲聊)$/u, ""))
        .filter((part) => part.length >= 2)
        .map((part) => {
          const pairs = Array.from(
            part.matchAll(/(?=(\p{Script=Han}{2}))/gu),
            (match) => match[1] ?? "",
          );
          const related = headings.filter(
            (other, i) => i !== index && pairs.some((pair) => other.includes(pair)),
          );
          return { part, index, score: related.length, pairs };
        }),
    )
    .sort((a, b) => b.score - a.score || a.part.length - b.part.length);
  const first = phrases[0];
  if (first?.score) {
    const second = phrases.find(
      (other) =>
        other.score &&
        other.index !== first.index &&
        !first.pairs.some((pair) => other.part.includes(pair)),
    );
    if (second) {
      const [a, b] =
        first.index < second.index ? [first.part, second.part] : [second.part, first.part];
      if (a.length + b.length <= 24) return "从" + a + "到" + b;
    }
    return headings[first.index] ?? first.part;
  }

  const ranked = headings.sort((a, b) => weight(b) - weight(a));
  function weight(heading: string) {
    return sections.find((block) => topic(block.heading) === heading)?.anchor_ids.length ?? 0;
  }
  const [main = "", next = ""] = ranked;
  return main.length + next.length <= 26 ? main + "、" + next : main;
}
