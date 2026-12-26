import type { ApiSchemas } from "../../api/client";
import type { Task } from "../../api/tasks";
import { readingBlock, readingTopic } from "./digestText";

// 旧接口把第一条主题或逐字稿摘录重复用作摘要，列表缺少来源标记，只显示计数。
const rebuilt = /^重建 \d+ 个主题$/u;

// 任务中心可同时出现转写、校对、阶段摘录、A/B 原始结果和阅读正文。
// 只对明确属于直播总结和主题的生成文字应用阅读规则。
export function taskReadingLabels(task: Task) {
  const { result_summary: summary, result_preview: preview } = task.context ?? {};
  if (task.kind !== "live.summary") return { summary, preview };
  if (summary && rebuilt.test(summary)) return { summary, preview: null };
  const row = readingBlock({ heading: summary ?? "", text: preview ?? "" });
  return { summary: row.heading, preview: row.text };
}

type Detail = ApiSchemas["TaskResultDetail"];

function topicSection(section: ApiSchemas["TaskResultSection"]) {
  // 任务投影可能给主题标题预置真实时间范围，去除前缀后才能正确识别逐字稿摘录。
  const prefix =
    section.heading.match(/^\d+:\d+:\d+(?:\.\d+)?–(?:\d+:\d+:\d+(?:\.\d+)?|未定) · /u)?.[0] ?? "";
  const row = readingTopic({
    heading: section.heading.slice(prefix.length),
    summary: section.text,
  });
  return { heading: prefix + row.heading, text: row.summary };
}

export function taskReadingDetail(kind: string, result: Detail): Detail {
  if ((kind !== "live.summary" && kind !== "live.topics") || result.source_text != null)
    return result;
  const { heading: title, text: brief } = readingBlock({
    heading: result.title ?? "",
    text:
      rebuilt.test(result.title ?? "") && result.brief === result.sections?.[0]?.text
        ? ""
        : (result.brief ?? ""),
  });
  const original = result.sections ?? [];
  const topics = kind === "live.topics" || rebuilt.test(result.title ?? "");
  const sections = original.map(topics ? topicSection : readingBlock);
  const changed =
    title !== (result.title ?? "") ||
    brief !== (result.brief ?? "") ||
    sections.some(
      (row, i) => row.heading !== original[i]?.heading || row.text !== original[i].text,
    );
  if (!changed) return result;
  // 与 task_context 的两种正文格式一致，时间轴复制不带任务标题与统计。
  const parts = kind === "live.summary" ? [title, brief] : [];
  for (const row of sections) parts.push([row.heading, row.text].filter(Boolean).join("\n"));
  const text = parts.filter(Boolean).join("\n\n");
  return text ? { ...result, title, brief, sections, text } : result;
}
