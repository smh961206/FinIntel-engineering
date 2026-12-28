import type { ApiSchemas } from "../../api/client";
import { chapterHeading, summarySection } from "./summaryTitle";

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

// 概览和分节共用一份去重记录。只收完整段落，避免截掉条件、否定或数字单位。
export function organizeSummary(title: string, brief: string, sections: Block[], notice = "") {
  const rows = sections.map(describe).filter((row) => row.text);
  const ofKind = (kind: string) => rows.filter((row) => row.kind === kind);
  const details = ofKind("详述").filter((row) => row.text.length <= 220);
  const leadText = brief.trim().length <= 360 ? brief.trim() : "";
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
    items.push({ heading: sub, text: row.text });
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
  return {
    title,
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

export type SummaryLayout = ReturnType<typeof organizeSummary>;
