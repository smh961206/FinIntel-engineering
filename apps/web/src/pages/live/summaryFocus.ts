import type { ApiSchemas } from "../../api/client";
import { summarySection } from "./summaryTitle";

type Block = ApiSchemas["LiveSummaryBlock"];

// 只比较已发布段落。标题里的“市场”或“投资”不足以证明正文有可供阅读的判断。
const finance =
  /稳市|稳定市场|增量政策|政策托举|降准|降息|加息|央行|净流[入出]|资金流|ETF|资金面|资产配置|流动性|成交量|投资者情绪|市场情绪|基本面|见底|底部|股指|指数|板块|估值|股息|分红|回购|融资|杠杆|回撤|持仓|仓位|退市|平仓|股价|成长股|价值股|银行股|资金成本|净利润|营收|现金流|产能|收益率/iu;
const peripheral =
  /买书|卖书|撕书|书籍互动|读者互动|粉丝|退书|签名|第?\d+页|劝(?:别人|他人)?买|劝(?:别人|他人)?卖/u;
const boundary =
  /(?:不构成|不能作为|不作为)(?:任何)?(?:操作|投资|买卖)建议|(?:并非|不是)劝(?:他人|别人)?买/u;
const conditional = /如果|除非|可能|风险|前提|尚未|取决于|但|条件/u;

function priority(row: Block) {
  if (!row.anchor_ids.length || !finance.test(row.text)) return 0;
  if (peripheral.test(row.text)) return 1;
  return /政策|资金|杠杆|回撤|股息|见底|流入|利润|如果|取决于|可能|预计/u.test(row.text) ? 3 : 2;
}

// 重点先于普通互动。同级保留原序，先给每个主题一个位置，再取同题第二段。
export function selectFinance(title: string, brief: Block, sections: Block[], notice: string) {
  const details = sections.filter(
    (row) => summarySection(row.heading)?.kind === "详述" && row.text.length <= 220,
  );
  const original = { title, brief, sections, notice };
  const intro = title + brief.text;
  const weak = peripheral.test(intro) && !finance.test(intro) && !conditional.test(brief.text);
  if (!weak && !details.some((row) => peripheral.test(row.text) && !finance.test(row.text)))
    return original;

  const ranked = details
    .filter((row) => priority(row) > 0)
    .sort((a, b) => priority(b) - priority(a));
  const seen = new Set<string>();
  const first: Block[] = [];
  for (const row of ranked) {
    const name = summarySection(row.heading)?.topic;
    if (name && !seen.has(name)) {
      first.push(row);
      seen.add(name);
    }
  }
  if (first.length < 2) return original;
  const ordered = [...new Set([...first, ...ranked])];
  const lead = first.find((row) => row.text.length <= 180 && priority(row) >= 2);
  const sub = lead && summarySection(lead.heading)?.sub;
  const other = sections.filter((row) => !details.includes(row));
  if (!weak || !lead || !sub || sub.length > 60)
    return { ...original, sections: [...new Set([...other, ...ordered, ...details])] };

  // 仅用整段有引用的原文替换偏题导语。保留独立的建议边界，避免把互动内容当作结论。
  const caution = [...other, brief].find(
    (row) => boundary.test(row.text) && !finance.test(row.text) && !conditional.test(row.text),
  );
  const retained = other.filter((row) => {
    const kind = summarySection(row.heading)?.kind;
    return kind === "详述" || finance.test(row.text) || conditional.test(row.text);
  });
  return {
    title: sub,
    brief: lead,
    sections: [...retained, ...ordered],
    notice: notice || caution?.text || "",
  };
}

// 下播分章汇编有时只剩摘录和少数模型分章。优先采用带完整出处的正文，
// 补充摘要可能混杂多个话题。按原有引用判断，不从原文生成新观点。
export function assemblyFocus(sections: Block[]) {
  const candidates = sections.filter(
    (row) =>
      row.text.length <= 180 &&
      row.heading.length <= 60 &&
      row.anchor_ids.length &&
      !peripheral.test(row.text) &&
      (finance.test(row.text) || /机构投资|宽基|海外市场|市场的?风险|贵金属/u.test(row.text)),
  );
  const supplement = (row: Block) => /^分章补充\s*·/u.test(row.heading);
  const main = candidates.filter((row) => !supplement(row));
  const refs = new Set(main.flatMap((row) => row.anchor_ids));
  const extra = candidates.filter(
    (row) => supplement(row) && !row.anchor_ids.some((id) => refs.has(id)),
  );
  return [...main.sort((a, b) => priority(b) - priority(a)), ...extra];
}
