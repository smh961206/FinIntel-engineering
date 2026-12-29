import type { ApiSchemas } from "../../api/client";
import { assemblyFocus, selectFinance } from "./summaryFocus";
import { chapterLayout, organizeSummary, type SummaryLayout } from "./summaryLayout";
import { railTopicLabel } from "./playbackTopicLabel";
import {
  chapterHeading,
  normalizeChapterHeadings,
  summarySection,
  summaryTitle,
} from "./summaryTitle";

// 只处理生成文字。时间轴重建、分章汇编和数字复核失败时都可能直接返回证据。
function isExcerpt(heading: string, text: string) {
  return (
    // 旧版归并分别去重、拼接标题和正文，无法从分号推断哪段是原话。
    /(?:^|[;；|｜·])\s*(?:逐字稿(?:原文|摘录)|原文摘录)(?:（主题待重建）)?\s*(?:$|[;；|｜])/u.test(
      heading,
    ) ||
    /^(?:原文摘录|逐字稿摘录|逐字稿原文)\s*[：:·]|^模型总结未完成，以下按原文顺序保留/u.test(text)
  );
}

// “窗口”也可能是交易、政策或时间概念，只在明确的叙述环境下移除。
const frame =
  /^(?:(?:本|全|整|当前|这一?)个?窗(?!口|户|帘|台|外|边|框|子|玻璃)|(?:本|全|整|当前|这一?)?个?窗口(?=(?:中|内)?(?:主播|博主|仅新增|主要(?:讲|围绕|讨论)|为(?:主播|博主)|谈到|提到|重申|[前后]半[^。]{0,48}(?:闲聊|寒暄|互动|读稿)|未(?:说明|给出|新增)|延续[^，；：。]*重申|为[^，；：。]*互动)))(?:中|内)?/u;
const repetition =
  /^(?:(?:所转为|属于?|仅为)?对(?:前|上)一?窗(?:口)?(?:已出现)?内容的重复|属(?:于)?(?:对)?前述(?:财经)?(?:读稿|闲聊|互动)?话题的延续(?:性强调|与口头互动)?|未展开实质内容|不构成主题性判断)$/u;
const transition =
  /^(?:仅新增|只有|仅有)(?:博主|主播)?(?:一句|少量)(?:口头)?(?:过渡语|寒暄|语气词)$/u;

function isCommentary(text: string) {
  if (/^(?:很短|较短|非常短|未涉及(?:具体|实质)?财经内容)$/u.test(text)) return true;
  const topics =
    /^(?:基本|主要|仅|多)?(?:为|是|属于)(?:收播前的|开场的)?(.+?)(?:的重复表达)?$/u.exec(text)?.[1];
  return topics
    ?.split(/[与和、]/u)
    .every((part) =>
      /^(?:情绪化|寒暄[式性]|自我|礼节性|用户|读者|观众|网友|口述|口语化?|口头|比喻式|总体|互动)?(?:感慨|寒暄|闲聊|告别|祝福|互动|交流|问答|对话|设问|观点|即兴讨论|提醒|提示|引导|重复|心态说教|方向性点评)$/u.test(
        part,
      ),
    );
}

// 只处理完整的编辑套话。披露范围、条件或判断依据可能包含相同词汇。
const evidence =
  /如果|假设|假如|若|只要|只有|除非|一旦|否则|前提|条件|限制|风险|不得|不能|不应|不宜|不代表|不构成(?!主题性判断)|并非|尚未|未必|不确定|不保证|仅供|提示投资者|公司|企业|发行人|证据|公告|披露|研报|招股书|财报|质疑|理由|原因|依据|核实|采信|警示|监管要求/u;
const emptyComment =
  /^(?:全程|整段)?(?:无实质(?:财经)?(?:信息|内容)|未涉及(?:具体|实质)?财经内容)$/u;
const shortChecklist =
  /^(?:(?:具体)?证券或财经数据|具体数据口径或可核验的?引文|可核验的?口径或具体标的)$/u;

function isChecklist(raw: string, minimum: number) {
  const text = raw.replace(frame, "");
  const list = /^(?:也|且|但)?(?:未(?:给出?|提供|新增|提及|指明|说明|涉及)|无)(.+)$/u.exec(
    text,
  )?.[1];
  if (!list) return false;
  // 转折通常携带判断的限制，只处理明确列举消息元数据的情况。
  if (text.startsWith("但") && !/(?:原文来源|消息(?:原文|来源))/u.test(list)) return false;
  const fields = text !== raw ? list.replace(/^[\p{Script=Han}]{2,8}的(?=具体)/u, "") : list;
  const items = fields.split(/[、或及与和]/u);
  return (
    (items.length >= minimum || shortChecklist.test(fields)) &&
    items.every((item) =>
      /^(?:具体|任何|明确的?|新的?)?(?:可核验的?)?(?:证券(?:代码|标的|名称)?|书名|文件|数量|数字|(?:财经)?数据(?:口径)?|(?:原文|消息|数据)?来源|口径|单位|标的|时段|幅度|消息原文|对象|生效安排|时间口径|发布(?:方|时间)|引文|币种|指数|个股|财经细节|细节|观点|政策|预测)$/u.test(
        item,
      ),
    )
  );
}

const vagueNumbers = /^(?:数字|数据)(?:与指代)?均无明确(?:口径|来源)(?:或来源)?$/u;

function cleanClause(raw: string, commentary: boolean, trailing: boolean, checklist: boolean) {
  const content = raw.replace(frame, "");
  const framed = content !== raw;
  if (
    repetition.test(content) ||
    transition.test(content) ||
    ((commentary || (checklist && content.startsWith("多为"))) && isCommentary(content)) ||
    (trailing && emptyComment.test(content)) ||
    (trailing && commentary && vagueNumbers.test(content)) ||
    (checklist && /^(?:相关)?(?:数字|数据)均为口述$/u.test(content)) ||
    (trailing && isChecklist(raw, commentary ? (framed ? 2 : 1) : 3))
  )
    return "";
  const narrative = framed
    ? content
        .replace(
          /^延续(?:主播|博主)(与|和)(观众|网友|读者|用户|粉丝)的(闲聊|交流|互动|对话|问答)/u,
          "博主继续$1$2$3",
        )
        .replace(/^延续(.+)的逐条重申$/u, "重申$1")
        .replace(/^(?:主要)?(?:为|是)(?=主播|博主|直播|互动|闲聊|读稿)/u, "")
    : content;
  return narrative
    .replace(/^(?:直播)?(读稿|朗读|问答|互动|闲聊|连线)延续$/u, "继续$1")
    .replace(/(延续|承接|与|和)(?:前|上)一?个?窗(?=的|\uE000)/gu, "$1此前")
    .replace(/(?:前一|上一|上|前)个?窗(?:口)?(?=已(?:出现|提到|提及)|提到|提及|所述)/gu, "此前")
    .replace(
      /(^|[\s｜、或与和由向据对称问请但若如按喷]|本场|随后|认为|提到|表示|仅新增|如果|来自|指出|其中|关于|最后|当时|本次|延续|直播中|(?:网友|观众|读者|粉丝)感谢|(?<!不)是(?=主播对))主播(?!行业|群体|们|岗位|培训|职业|招聘|带货|从业|资格|收入|薪资|这个职业|的(?:工作|职业|收入|岗位))/gu,
      "$1博主",
    );
}

const quoteEnds: Record<string, string> = {
  "“": "”",
  "「": "」",
  "『": "』",
  "‘": "’",
  "《": "》",
  '"': '"',
  "'": "'",
};

// 同形嵌套也要读到最外层结束。缺失闭引号时保护至文末，原有占位字符也按序还原。
function maskQuotes(text: string, originals: string[]) {
  let masked = "";
  let from = 0;
  for (let i = 0; i < text.length; i++) {
    const open = text.charAt(i);
    const close = quoteEnds[open];
    if (!close && open !== "\uE000") continue;
    masked += text.slice(from, i) + "\uE000";
    const start = i;
    if (close) {
      let depth = 1;
      while (++i < text.length) {
        if (text[i] === close) {
          if (--depth === 0) break;
        } else if (text[i] === open) depth++;
      }
    }
    from = i + 1;
    originals.push(text.slice(start, from));
  }
  return masked + text.slice(from);
}

function cleanSentence(body: string) {
  const parts = body.split(/([；，：:]+)/u);
  const commentary = frame.test(body.trimStart());
  // 只清理句尾的缺项清单。后接判断、条件或因果时，这些信息可能就是依据。
  let tail = parts.length;
  const protectedContext = evidence.test(body);
  for (let i = parts.length - 1; !protectedContext && i >= 0; i -= 2) {
    const raw = (parts[i] ?? "").trim();
    const clause = raw.replace(frame, "");
    if (
      clause &&
      !isChecklist(raw, 1) &&
      !emptyComment.test(clause) &&
      !vagueNumbers.test(clause) &&
      !repetition.test(clause) &&
      !transition.test(clause)
    )
      break;
    tail = i;
  }
  const checklist = parts.slice(tail).some((part) => isChecklist(part.trim(), 3));
  let result = "";
  let separator = "";
  for (const [i, part] of parts.entries()) {
    if (/^[；，：:]+$/u.test(part)) {
      separator = part;
      continue;
    }
    if (!part) continue;
    const raw = part.trim();
    // 冒号引出的缺项可能正是博主质疑公告或研报的理由。
    if (result && i === tail && /[：:]/u.test(separator)) tail = parts.length;
    // 出现实质内容后，不再把后面的单项缺失或判断当作空话。
    const clause = cleanClause(raw, commentary && !result, i >= tail, checklist && i === tail - 2);
    if (!clause) continue;
    result += (result ? separator : "") + part.replace(raw, () => clause);
    separator = "";
  }
  return result + (result && body.endsWith(separator) ? separator : "");
}

export function digestText(text: string) {
  if (isExcerpt("", text)) return text;
  const originals: string[] = [];
  const masked = maskQuotes(text, originals);
  let index = 0;
  let previous = "";
  return masked
    .replace(/([^。！？\n]*)([。！？]+|\n|$)/gu, (_, body: string, end: string) => {
      const sentence = cleanSentence(body);
      const duplicate = end === "。" && sentence && sentence === previous;
      previous = end === "。" && !sentence.includes("\uE000") ? sentence : "";
      if (duplicate || (body && !sentence && end !== "\n")) return "";
      return sentence + end;
    })
    .replace(/\uE000/gu, () => originals[index++] ?? "")
    .trim();
}

export function readingTopic<T extends { heading: string; summary: string }>(topic: T) {
  if (isExcerpt(topic.heading, topic.summary)) return topic;
  // 只缩短整条均为语气词或未完引子的旧稿。保留原话、时间和全部定位字段。
  const reply =
    /^(?:主播|博主)以(?:一句)?“(嗯+|啊+|哦+|有一个)”作简短回应，未展开(?:新话题|具体内容)。?$/u.exec(
      topic.summary.trim(),
    );
  if (reply?.[1] && /^(?:简短应答|简述有一项内容|简短回应)$/u.test(topic.heading.trim())) {
    return { ...topic, heading: "简短回应", summary: "“" + reply[1] + "”" };
  }
  const heading = digestText(topic.heading) || "话题回顾";
  // 短过渡本身也能区分相邻的同名主题。正文精简为空时保留来源明确的过渡说明。
  const firstClause =
    topic.summary
      .split(/[，；。]/u, 1)[0]
      ?.trim()
      .replace(frame, "") ?? "";
  const summary =
    digestText(topic.summary) ||
    (transition.test(firstClause) && firstClause.endsWith("过渡语")
      ? firstClause.replace("主播", "博主") + "。"
      : "");
  // 长标题在列表中可能被缩短，保留正文里的完整信息。
  const repeated = railTopicLabel(heading) === heading && summary.replace(/。$/u, "") === heading;
  return {
    ...topic,
    heading,
    summary: repeated ? "" : summary,
  };
}

// 只合并展示，播放、复制、检索与来源任务仍指向原条目的时间和编号。
export function timelineGroups(
  topics: ApiSchemas["TimelineEntry"][],
  gaps: readonly { start_ms: number; end_ms: number | null }[],
) {
  const groups: { start_ms: number | null; rows: ApiSchemas["TimelineEntry"][] }[] = [];
  for (const topic of topics) {
    const group = groups.at(-1);
    const prev = group?.rows.at(-1);
    const start = topic.start_ms;
    const end = prev?.end_ms;
    if (
      group &&
      prev &&
      topic.heading === "简短回应" &&
      /^(?:“(?:嗯+|啊+|哦+|有一个)”|有一个[。！]?)$/u.test(topic.summary.trim()) &&
      topic.part_no === prev.part_no &&
      start !== null &&
      end != null &&
      start >= end &&
      !gaps.some((g) => g.start_ms <= start && (g.end_ms === null || g.end_ms > end))
    ) {
      group.rows.push(topic);
    } else groups.push({ start_ms: start, rows: [topic] });
  }
  return groups;
}

export function readingBlock<T extends { heading: string; text: string }>(item: T) {
  if (isExcerpt(item.heading, item.text)) {
    return {
      ...item,
      text: item.text.replace(
        /^模型总结未完成，以下按原文顺序保留本窗逐字稿：/u,
        "模型总结未完成，以下按原文顺序保留逐字稿：",
      ),
    };
  }
  return {
    ...item,
    heading: summarySection(item.heading)
      ? item.heading
          .split(/([|｜])/u)
          .map(digestText)
          .join("")
      : digestText(item.heading),
    text: digestText(item.text),
  };
}

// 旧总结会在日常对话的多个栏目重复交代财经范围。只去掉独立的范围说明，
// 不按“不”“未”等关键词过滤判断，也不改写引语、摘录或带条件的句子。
const financeScope =
  /^(?:(?:本场|全场|整场|本段|该段|全程|此次|本次)(?:直播|对话|交流|内容)?|直播内容)?(?:无|没有(?:涉及|提及|出现)?|未涉及|不涉及|未出现|未提及)(?:任何)?(?:具体|实质性?|相关)?(?:财经(?:类|相关)?(?:内容|话题|信息|讨论)|证券市场(?:投资)?(?:相关)?(?:表述|话题|讨论))[。！]?$/u;

// 只识别完整范围标题。保留有内容的子标题，不把普通竖线标题当成栏目。
function summaryHeading(heading: string) {
  const tag = summarySection(heading);
  if (!tag) return financeScope.test(chapterHeading(heading).trim()) ? "" : heading;
  if (financeScope.test(tag.topic)) return financeScope.test(tag.sub) ? "" : tag.sub;
  return financeScope.test(tag.sub) ? tag.topic : heading;
}

function summaryBlock(row: ApiSchemas["LiveSummaryBlock"]) {
  if (isExcerpt(row.heading, row.text)) return readingBlock(row);
  const originals: string[] = [];
  let index = 0;
  const text = maskQuotes(row.text, originals)
    .replace(/([^。！？\n]+)([。！？]+|\n|$)/gu, (source, body: string, end: string) => {
      if (end.includes("？") || evidence.test(body) || body.includes("\uE000")) return source;
      const parts = body.split(/([，；])/u);
      while (parts.length && financeScope.test(parts.at(-1)?.trim() ?? "")) {
        parts.pop();
        parts.pop();
      }
      return parts.length ? parts.join("") + end : "";
    })
    .replace(/\uE000/gu, () => originals[index++] ?? "");
  const heading = summaryHeading(row.heading);
  if (!text.trim() && row.text.trim() && heading) {
    // 旧稿有时把唯一的实质信息写在标题。只删明确的栏目名，其余按原文保留。
    const tag = summarySection(heading);
    const parts = tag ? [tag.topic, tag.sub] : [chapterHeading(heading)];
    const facts = parts.filter(
      (part) =>
        part &&
        !/^(?:核心摘要|主题摘要|摘要|整场总结|核心结论|结论|内容范围|财经范围|内容|闲聊|日常对话|无实质内容)$/u.test(
          part.trim(),
        ),
    );
    if (facts.length) return { ...row, heading: "", text: facts.join(" · ") };
  }
  return readingBlock({ ...row, heading, text });
}

function shortBrief(row: ApiSchemas["LiveSummaryBlock"]) {
  // 极短场可能只有同义的范围说明。没有其他正文可展示时，保留首句原话。
  const sentences = row.text.trim().match(/[^。！？\n]+[。！？]?/gu);
  const first = sentences?.[0];
  if (first && sentences.every((part) => financeScope.test(part.trim()))) {
    return { ...row, heading: summaryHeading(row.heading), text: first };
  }
  return row;
}

export function readingSummary(summary: ApiSchemas["LiveTranscriptSummary"]) {
  return projectSummary(summary, normalizeChapterHeadings(summary.sections));
}

function projectSummary(
  summary: ApiSchemas["LiveTranscriptSummary"],
  rows: ApiSchemas["LiveSummaryBlock"][],
) {
  // 部分汇编会同时带上概览和分章。只在阅读投影去掉原文、栏目和非空引用都相同的重复项。
  // 要在精简称谓前比较，保留同名分章、摘录及不同出处的相同表述。
  const seen = new Set<string>();
  const sections = rows
    .filter(({ heading, text, anchor_ids }) => {
      if (!summary.partial || !anchor_ids.length || isExcerpt(heading, text)) return true;
      const tag = summarySection(heading);
      if (!tag) return true;
      const key = JSON.stringify([tag, text, anchor_ids]);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .map(summaryBlock);
  // 离线原文索引也读取 sections，空栏目只从概览中隐藏，不能丢掉引用关系。
  const visible = sections.filter((row) => row.text.trim());
  const cleaned = summaryBlock(summary.brief);
  const brief = cleaned.text || visible.length ? cleaned : shortBrief(summary.brief);
  const kinds = new Set(visible.map(({ heading }) => summarySection(heading)?.kind));
  const structured = kinds.has("结论") && (kinds.has("专题") || kinds.has("详述"));
  const reading = {
    ...summary,
    title: summaryHeading(digestText(summary.title)),
    brief: structured && brief.heading === "核心摘要" ? { ...brief, heading: "主题摘要" } : brief,
    sections,
  };
  // 范围标题已撤下且没有可用小标题时，避免把正文首句再显示为主标题。
  const title =
    !reading.title && !visible.some((row) => row.heading)
      ? "整场总结"
      : summaryTitle({ ...reading, sections: visible });
  return { ...reading, title: !title || financeScope.test(title) ? "整场总结" : title };
}

// 只分离整段独立的免责声明。混有观点、条件或具体风险的段落仍按完整正文处理。
const standaloneNotice =
  /^(?:(?:博主|主播)?(?:明确)?(?:表示|强调|提醒|声明|指出)?[，：]?)?(?:相关表述|上述(?:内容|表述|观点)|所述内容|以上(?:内容|观点)|本人观点|本场(?:内容|直播)|这些话|发言)?(?:不构成|不能作为|不作为|并非|不是|非)(?:任何)?(?:投资|操作|买卖|交易)建议[。！]?$/u;

// 只从报告中选完整的摘要和要点。先排除证据，避免旧汇编拿摘录生成标题。
// 这里不改变完整阅读数据和引用索引，原始报告仍可用于核查。
export function summaryHighlights(source: ApiSchemas["LiveTranscriptSummary"]): SummaryLayout {
  const rawHeading =
    /(?:^|[；;｜|·])\s*(?:原文|原稿|逐字稿|逐字稿原文|逐字稿摘录|原文摘录)(?:（主题待重建）)?\s*(?:$|[；;｜|·])/u;
  const evidenceText = new Set(
    source.citations
      .flatMap((line) => [line.text, line.raw_text])
      .filter(Boolean)
      .map((text) => text.trim()),
  );
  function excerpt({ heading, text }: Pick<ApiSchemas["LiveSummaryBlock"], "heading" | "text">) {
    const body = text.trim();
    return (
      isExcerpt(heading, body) ||
      rawHeading.test(heading) ||
      /(?:^|\s)(?:原文(?:摘录)?|原稿|逐字稿(?:原文|摘录)?)\s*[：:｜|·]|^(?:本场可用的)?逐字稿(?:此处)?只留/u.test(
        body,
      ) ||
      body === "此段含未匹配的数字，请查看下方引用。" ||
      evidenceText.has(body)
    );
  }
  const usable = source.sections.filter((row) => !excerpt(row));
  let sections = usable.filter((row) => !standaloneNotice.test(row.text.trim()));
  const titleIsExcerpt = excerpt({ heading: source.title, text: source.title });
  // 旧版 collect_entries 也会把所有主题串起来充当 brief。
  const body = source.brief.text.trim();
  const assembled =
    source.sections.length > 1 &&
    (source.sections.map((row) => row.text).join(" ") === body ||
      source.sections.map((row) => row.heading).join("、") === body);
  const briefIsExcerpt = excerpt(source.brief);
  const local = source.limitations.includes(
    "概览或详述未完成，以下仅按已校验的分章和原文引用汇编。",
  );
  const noOverview =
    source.title === "下播分章汇编" || (source.title === "整场总结 · 分章汇编" && local);
  // 直接使用已核验的章节。汇编的 brief 可能只是第一章，同源重复一次也不能算整场摘要。
  if (
    noOverview &&
    (local ||
      (body &&
        sections.some(
          (row) =>
            row.text.trim() === body &&
            row.anchor_ids.length > 0 &&
            row.anchor_ids.every((id) => source.brief.anchor_ids.includes(id)),
        ))) &&
    !sections.some((row) => summarySection(row.heading))
  ) {
    const order = new Map(source.citations.map((line, i) => [line.anchor_id, i]));
    const valid = (row: typeof source.brief) =>
      row.anchor_ids.length > 0 && row.anchor_ids.every((id) => order.has(id));
    const first = (row: typeof source.brief) =>
      Math.min(...row.anchor_ids.map((id) => order.get(id) ?? Infinity));
    const rows = sections.filter(valid);
    if (
      body &&
      !briefIsExcerpt &&
      !assembled &&
      !body.startsWith("本场依次谈到") &&
      !standaloneNotice.test(body) &&
      valid(source.brief) &&
      !rows.some((row) => row.text.trim() === body)
    )
      rows.push(source.brief);
    const disclaimer = usable.find((row) => valid(row) && standaloneNotice.test(row.text.trim()));
    return chapterLayout(
      rows.sort((a, b) => first(a) - first(b)).map(summaryBlock),
      disclaimer?.text.trim() ?? "",
    );
  }
  const notice =
    !briefIsExcerpt && standaloneNotice.test(body)
      ? body
      : usable.find((row) => standaloneNotice.test(row.text.trim()))?.text.trim();
  const brief =
    assembled || briefIsExcerpt || body === notice || body.startsWith("本场依次谈到")
      ? { ...source.brief, text: "", heading: "" }
      : source.brief;
  const assembly = source.title === "下播分章汇编" && !brief.text.trim();
  if (assembly) {
    const refs = new Set(source.citations.map((item) => item.anchor_id));
    sections = sections.filter(
      (row) => row.anchor_ids.length && row.anchor_ids.every((id) => refs.has(id)),
    );
  }
  // 保留显式专题的身份，不把被推断为详述的旧分章排到它们前面。
  const explicit = sections.some((row) => summarySection(row.heading)?.kind === "详述");
  const reading = projectSummary(
    {
      ...source,
      title: titleIsExcerpt || standaloneNotice.test(source.title.trim()) ? "" : source.title,
      brief,
    },
    explicit ? sections : normalizeChapterHeadings(sections),
  );
  if (assembly && !reading.sections.some((row) => summarySection(row.heading))) {
    const [lead, ...other] = assemblyFocus(reading.sections);
    if (lead) {
      const title = chapterHeading(lead.heading).split(/[｜|]/u, 1)[0]?.trim();
      const items = other.map((row) => ({
        ...row,
        heading: "要点｜" + chapterHeading(row.heading).replace(/[｜|]/gu, " · "),
      }));
      return organizeSummary(title || "整场总结", lead, items, notice ?? "");
    }
  }
  const duplicated = reading.brief.text.split(/[。！？\n]/u, 1)[0]?.trim() === reading.title;
  const title =
    !duplicated && reading.title.length <= 60 && !rawHeading.test(reading.title)
      ? reading.title
      : "整场总结";
  const selected = selectFinance(title, reading.brief, reading.sections, notice ?? "");
  const view = organizeSummary(selected.title, selected.brief, selected.sections, selected.notice);
  return local ? { ...view, status: "整场总结待补全，以下为已核验的内容。" } : view;
}

// 页签、正文、来源任务和进度共用同一份短稿。按响应对象缓存，避免播放每一帧都重新整理长报告。
type Report = ApiSchemas["LiveTranscriptSummary"];
const readingViews = new WeakMap<Report, ReturnType<typeof summaryHighlights> | null>();

export function readableSummary(source: Report) {
  const cached = readingViews.get(source);
  if (cached !== undefined) return cached;
  const view = summaryHighlights(source);
  const readable =
    view.lead ||
    [view.points, view.topics, view.notes, view.responses, view.chapters].some(
      (group) => group.length,
    );
  const result = readable ? view : null;
  readingViews.set(source, result);
  return result;
}
