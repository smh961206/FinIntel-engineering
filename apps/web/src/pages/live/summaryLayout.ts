import type { ApiSchemas } from "../../api/client";
import { chapterHeading, combineTopics, summarySection } from "./summaryTitle";

type Block = ApiSchemas["LiveSummaryBlock"];
type Item = { heading: string; text: string };
type Chapter = { heading: string; items: Item[] };

function describe(row: Block) {
  const tag = summarySection(row.heading);
  const heading = tag?.topic ?? chapterHeading(row.heading);
  const sub = tag?.sub ?? "";
  const text = row.text.trim();
  // 旧汇编的互动栏目只有“主题｜小标题”，不能把一般市场分析归为问答。
  const reply = /^(?:网友反馈|网友提问|互动问答|网友互动|观众提问)\s*[｜|]\s*(.+)$/u.exec(heading);
  if (!tag && reply?.[1]) return { kind: "回应", heading: reply[1], sub, text };
  return { kind: tag?.kind ?? "", heading, sub, text };
}

function label(heading: string, text: string, title: string) {
  return heading && !text.startsWith(heading) && heading !== title ? heading + "：" + text : text;
}

// 只在概览比较时消去引介语，保留实际展示的原句。不同来源、条件、数字和引语不合并。
function overviewPhrases(text: string) {
  return text
    .replace(/^开场问候后，/u, "")
    .replace(/^话题集中在([^，。；：]{1,12})上：/u, "$1，")
    .replace(/^(?:说明|阐明)(.+?)立场，/u, "$1，")
    .replace(/(?:博主|主播)(?:说明|表示|指出|强调)(?:所讲内容|这)?(?:是)?/gu, "")
    .replace(/(?:博主|主播)以一项([^，。]+)为例，(?:明确|说明)其性质是/u, "$1，")
    .replace(/而非/gu, "，非")
    .replace(/(?:并非|不是)/gu, "非")
    .replace(/劝(?:别人|他人)?(买|卖)(?:入|出)?/gu, "劝$1")
    .replace(/时(?=，)/gu, "")
    .split(/[，。；：、？！\n]/u)
    .map((part) => part.trim())
    .filter(Boolean);
}

function coveredByLead(text: string, lead: string[], heading = "") {
  if (
    /[0-9０-９%％“”「」]|如果|除非|前提|只有|否则|未必|风险|建议|可能|但|尚未/u.test(text + heading)
  )
    return false;
  const parts = overviewPhrases(text);
  // 不能把“看好”当成“不看好”的重复。分句依次匹配，不能跨越相反判断。
  let start = 0;
  for (const part of parts) {
    const index = lead.findIndex(
      (phrase, i) =>
        i >= start &&
        phrase.includes(part) &&
        !/(?:不|非|未|没|否认|反对|无)/u.test(phrase.slice(0, phrase.indexOf(part))),
    );
    if (index < 0) return false;
    start = index + 1;
  }
  return parts.join("").length >= 5;
}

// 概览和分节共用一份去重记录。只收完整段落，避免截掉条件、否定或数字单位。
export function organizeSummary(title: string, brief: Block, sections: Block[], notice = "") {
  const leadText = brief.text.trim().length <= 360 ? brief.text.trim() : "";
  const phrases = /(?:如果|假如|一旦|除非|只有|前提|有条件|若|否则|未必|并不|风险|可能|尚未)/u.test(
    leadText,
  )
    ? []
    : overviewPhrases(leadText);
  const anchors = new Set(brief.anchor_ids);
  const rows = sections
    .filter((row) => {
      const kind = summarySection(row.heading)?.kind;
      if (!leadText || (kind !== "结论" && kind !== "专题")) return true;
      return (
        !row.anchor_ids.some((id) => anchors.has(id)) ||
        !coveredByLead(row.text, phrases, row.heading)
      );
    })
    .map(describe)
    .filter((row) => row.text);
  const ofKind = (kind: string) => rows.filter((row) => row.kind === kind);
  const details = ofKind("详述").filter((row) => row.text.length <= 220);
  const conclusions = ofKind("结论");
  const fallback = !leadText && !conclusions.length;
  // 有足够的已发布专题时，用首个短段恢复摘要。核心结论采用原有小标题，
  // 条件和依据在同页编号分节中原样呈现，不能单独取标题丢掉正文。
  const lead =
    fallback && details.length >= 4 && details[0] && details[0].text.length <= 150
      ? details[0].text
      : leadText;
  const seen = new Set([lead, ...lead.split("\n").map((line) => line.trim())]);
  let remaining = 1100 - lead.length;
  let overview = 360 - lead.length;
  const points: string[] = [];
  const chapters = new Map<string, Chapter>();
  const topics: Item[] = [];
  const notes: Item[] = [];
  const responses: Item[] = [];

  function point(heading: string, text: string) {
    const line = label(heading, text, title);
    if (
      points.length === 3 ||
      seen.has(text) ||
      seen.has(line) ||
      (lead && text === title) ||
      line.length > Math.min(overview, remaining)
    )
      return;
    points.push(line);
    seen.add(text);
    seen.add(line);
    overview -= line.length;
    remaining -= line.length;
  }
  for (const row of conclusions) point(row.heading, row.text);

  function collect(target: Item[], row: Item, count: number) {
    const cost = row.heading.length + row.text.length;
    if (target.length >= count || seen.has(row.text) || cost > Math.min(remaining, 240)) return;
    target.push({ heading: row.heading, text: row.text });
    remaining -= cost;
    seen.add(row.text);
  }
  for (const row of ofKind("专题")) collect(topics, row, 2);
  for (const row of ofKind("要点")) collect(notes, row, 3);
  for (const row of ofKind("回应")) collect(responses, row, 3);

  for (const row of details) {
    if (seen.has(row.text)) continue;
    const existing = chapters.get(row.heading);
    if (!existing && chapters.size === 3) {
      if (fallback) {
        const item = {
          heading: row.text.includes(row.sub) ? row.heading : row.heading + " · " + row.sub,
          text: row.text,
        };
        if (topics.length < 2) collect(topics, item, 2);
        else collect(notes, item, 3);
      }
      continue;
    }
    const heading = existing?.heading ?? "一二三".charAt(chapters.size) + "、" + row.heading;
    const items = existing?.items ?? [];
    const sub = String(items.length + 1) + ". " + row.sub;
    const cost = sub.length + row.text.length + (existing ? 0 : heading.length);
    if (items.length === 2 || cost > remaining) continue;
    if (!existing) chapters.set(row.heading, { heading, items });
    items.push({ heading: row.sub, text: row.text });
    seen.add(row.text);
    remaining -= cost;
    if (fallback && !existing) point(row.heading, row.sub);
  }
  if (!lead && !points.length && !topics.length && !notes.length && !chapters.size) {
    for (const row of ofKind("")) {
      if (/^(?:开场|收尾|结束语|寒暄|直播氛围)(?:$|\s*[｜|·])/u.test(row.heading)) continue;
      point(row.heading, row.text);
    }
  }
  // 有摘要时也可能整栏被去重。只前移已入选分节的小标题，依据和条件留在原章。
  // 每章至多用一次，先补一条结论，余下不同主题补专题。原有栏目保持不变。
  const needTopics = topics.length === 0;
  const overviewMissing = !points.length || needTopics;
  const restore = leadText && overviewMissing && chapters.size > 1;
  for (const [name, chapter] of chapters) {
    const first = chapter.items[0];
    if (!first) continue;
    const sub = first.heading;
    if (
      restore &&
      sub !== name &&
      sub !== title &&
      !seen.has(sub) &&
      !lead.includes(sub) &&
      !coveredByLead(sub, phrases) &&
      !/[…。？！?]$/u.test(sub) &&
      name.length + 1 <= remaining
    ) {
      // 小标题已计入分节预算，移到概览后只需补上栏目名的开销。
      const line = label(name, sub, title);
      if (!points.length && line.length <= overview) {
        points.push(line);
        overview -= line.length;
        remaining -= line.length - sub.length;
        first.heading = "";
      } else if (needTopics && topics.length < 2 && name.length + sub.length <= 240) {
        topics.push({ heading: name, text: sub });
        remaining -= name.length;
        first.heading = "";
      }
      if (!first.heading) seen.add(sub);
    }
    if (first.heading) {
      chapter.items.forEach((item, index) => {
        item.heading = String(index + 1) + ". " + item.heading;
      });
    }
  }
  const generic = title === "整场总结" || (anchors.size === 1 && coveredByLead(title, phrases));
  return {
    title: generic ? (restore ? combineTopics([...chapters.keys()]) : "整场总结") : title,
    lead,
    points,
    topics,
    notes,
    responses,
    chapters: [...chapters.values()],
    notice:
      notice.length <= Math.min(overview, remaining) &&
      ![...seen].some((text) =>
        /(?:不构成|不能作为|不作为)(?:任何)?(?:操作|投资|交易|买卖)建议/u.test(text),
      )
        ? notice
        : "",
  };
}

export type SummaryLayout = ReturnType<typeof organizeSummary> & { status?: string };

// 未生成整场概览时，每项都是独立的章节摘要。不能套用整场短稿的篇幅或栏目上限。
export function chapterLayout(rows: Block[], notice: string): SummaryLayout {
  const seen = new Set<string>();
  const chapters: Chapter[] = [];
  for (const row of rows) {
    const text = row.text.trim();
    const key = JSON.stringify([text, row.anchor_ids]);
    if (!text || seen.has(key)) continue;
    seen.add(key);
    const name = chapterHeading(row.heading).trim() || "章节摘要";
    chapters.push({
      heading: String(chapters.length + 1).padStart(2, "0") + "　" + name,
      items: [{ heading: "", text }],
    });
  }
  return {
    title: "章节摘要",
    status: "整场总结待补全。以下按直播顺序展示已核验的章节摘要。",
    lead: "",
    points: [],
    topics: [],
    notes: [],
    responses: [],
    chapters,
    notice,
  };
}
