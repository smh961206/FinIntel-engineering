import type { ApiSchemas } from "../../api/client";
import { railTopicLabel } from "./playbackTopicLabel";

// 只处理生成文字。时间轴重建、分章汇编和数字复核失败时都可能直接返回证据。
function isExcerpt(heading: string, text: string) {
  return (
    /^(?:分章补充\s*·\s*)?(?:逐字稿(?:原文|摘录)|原文摘录)(?:（主题待重建）)?$/u.test(heading) ||
    /^(?:原文摘录|逐字稿摘录|逐字稿原文)\s*[：:·]|^模型总结未完成，以下按原文顺序保留/u.test(text)
  );
}

// “窗口”也可能是交易、政策或时间概念，只在明确的叙述环境下移除。
const frame =
  /^(?:(?:本|全|整|当前|这一?)个?窗(?!口|户|帘|台|外|边|框|子|玻璃)|(?:本|全|整|当前|这一?)?个?窗口(?=(?:中|内)?(?:主播|博主|仅新增|主要(?:讲|围绕|讨论)|为(?:主播|博主)|谈到|提到|重申|未(?:说明|给出|新增)|延续[^，；：。]*重申|为[^，；：。]*互动)))(?:中|内)?/u;
const repetition =
  /^(?:(?:所转为|属于?|仅为)?对(?:前|上)一?窗(?:口)?(?:已出现)?内容的重复|属(?:于)?(?:对)?前述(?:财经)?(?:读稿|闲聊|互动)?话题的延续(?:性强调|与口头互动)?|未展开实质内容|无实质财经内容|不构成主题性判断)$/u;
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

// 单项缺失通常是具体的不确定性。只有明确在概述处理过程时才略去较短的清单。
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
    items.length >= minimum &&
    items.every((item) =>
      /^(?:具体|任何|可核验的?|明确的?|新的?)?(?:证券(?:代码|标的|名称)?|书名|文件|数量|数字|数据(?:口径)?|(?:原文|消息|数据)?来源|口径|单位|标的|时段|幅度|消息原文|对象|生效安排|时间口径|发布(?:方|时间)|引文|币种|指数|个股|财经细节|细节|观点)$/u.test(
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
        .replace(/^(?:主要)?(?:为|是)(?=主播|博主)/u, "")
    : content;
  return narrative
    .replace(/延续(?:前|上)一?个?窗(?=的|\uE000)/gu, "延续此前")
    .replace(/(?:前一|上一|上|前)个?窗(?:口)?(?=已(?:出现|提到|提及)|提到|提及|所述)/gu, "此前")
    .replace(
      /(^|[\s｜、或与和由向据对称问请但若如按喷]|本场|随后|认为|提到|表示|仅新增|如果|来自|指出|其中|关于|最后|当时|本次|延续)主播(?!行业|群体|们|岗位|培训|职业|招聘|带货)/gu,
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
  for (let i = parts.length - 1; i >= 0; i -= 2) {
    const raw = (parts[i] ?? "").trim();
    const clause = raw.replace(frame, "");
    if (
      clause &&
      !isChecklist(raw, 1) &&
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
  const heading = digestText(topic.heading) || "话题回顾";
  const summary = digestText(topic.summary);
  // 长标题在列表中可能被缩短，保留正文里的完整信息。
  const repeated = railTopicLabel(heading) === heading && summary.replace(/。$/u, "") === heading;
  return {
    ...topic,
    heading,
    summary: repeated ? "" : summary,
  };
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
    heading: item.heading.split("｜").map(digestText).join("｜"),
    text: digestText(item.text),
  };
}

export function readingSummary(summary: ApiSchemas["LiveTranscriptSummary"]) {
  return {
    ...summary,
    title: digestText(summary.title),
    brief: readingBlock(summary.brief),
    sections: summary.sections.map(readingBlock),
  };
}
