import type { ApiSchemas } from "../../api/client";

type Summary = ApiSchemas["LiveTranscriptSummary"];

export const summaryGroups = [
  ["结论", "核心结论"],
  ["专题", "重点专题"],
  ["要点", "补充要点"],
  ["回应", "互动与回应"],
] as const;

// 与 PT-010 的章节协议一致。旧版汇编可能混有普通分章，不能靠摘要名称或位置判断。
export function summarySection(heading: string) {
  const parts = heading.split(/[|｜]/u).map((part) => part.trim());
  const [kind, topic, sub] = parts;
  if (!kind || !topic) return null;
  if (kind === "详述" && parts.length === 3 && sub) return { kind, topic, sub };
  if (parts.length === 2 && summaryGroups.some(([tag]) => tag === kind)) {
    return { kind, topic, sub: "" };
  }
  return null;
}

export function chapterHeading(heading: string) {
  return heading.replace(/^分章补充\s*·\s*(?=\S)/u, "");
}

// 旧汇编没有“详述”前缀。单独的竖线也可能是标题正文，只有相邻同主题
// 的不同小节，或已登记的专题、详述能印证层级时，才补足阅读协议。
export function normalizeChapterHeadings(sections: Summary["sections"]) {
  const known = new Set<string>();
  const candidates = sections.map(({ heading }) => {
    const tag = summarySection(heading);
    if (tag?.kind === "专题" || tag?.kind === "详述") known.add(tag.topic);
    if (tag || /["“”‘’「」『』《》【】（）()\n]/u.test(heading)) return null;
    const parts = chapterHeading(heading)
      .split(/[|｜]/u)
      .map((part) => part.trim());
    const [topic, sub] = parts;
    if (
      parts.length !== 2 ||
      !topic ||
      !sub ||
      topic === "详述" ||
      summaryGroups.some(([kind]) => kind === topic) ||
      /逐字稿原文|逐字稿摘录|原文摘录/u.test(heading)
    )
      return null;
    return { topic, sub };
  });
  return sections.map((row, index) => {
    const part = candidates[index];
    if (!part) return row;
    const adjacent = [candidates[index - 1], candidates[index + 1]].some(
      (other) => other?.topic === part.topic && other.sub !== part.sub,
    );
    if (!adjacent && !known.has(part.topic)) return row;
    return { ...row, heading: `详述｜${part.topic}｜${part.sub}` };
  });
}

function topic(value: string) {
  const text = chapterHeading(value.replace(/^#+\s*/, "")).trim();
  return /^(?:(?:整场|本场)?(?:直播)?(?:总结|回顾|摘要)(?:\s*[·・]\s*分章汇编)?|总结标题|核心摘要|待核对主题|开场|收尾|结束语|问答|观点|近况|(?:下播)?分章汇编)$/.test(
    text,
  )
    ? ""
    : text;
}

// 旧汇编没有独立标题。只摘录已发布主题，避免拼接数字、引语或改写原有判断。
export function summaryTitle({ title, sections, brief }: Summary) {
  const existing = topic(title.trim());
  if (existing) return existing;

  const subjects = sections.map(({ heading, anchor_ids }) => {
    const tag = summarySection(heading);
    return {
      name: topic(tag?.topic ?? heading),
      featured: tag?.kind === "专题",
      weight: anchor_ids.length,
    };
  });
  const featured = [
    ...new Set(
      subjects
        .filter((item) => item.featured)
        .map((item) => item.name)
        .filter(Boolean),
    ),
  ];
  // 专题已有明确主次，沿用原顺序与完整措辞，不从相似短语推断先后关系。
  if (featured.length) return combineTopics(featured);
  const headings = [...new Set(subjects.map((item) => item.name).filter(Boolean))];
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

  function weight(heading: string) {
    return subjects.find((item) => item.name === heading)?.weight ?? 0;
  }
  return combineTopics(headings.sort((a, b) => weight(b) - weight(a)));
}

export function combineTopics([main = "", next = ""]: string[]) {
  return next && main.length + next.length <= 26 ? main + "、" + next : main;
}
