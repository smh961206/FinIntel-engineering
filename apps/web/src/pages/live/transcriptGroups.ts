import type { ApiSchemas } from "../../api/client";

type Segment = ApiSchemas["TranscriptSegment"];
type Gap = { start_ms: number; end_ms: number | null };
type LayoutSource = NonNullable<ApiSchemas["TranscriptReadingBreaks"]["source"]> | "temporary";

export const layoutLabels = {
  model: "模型分段",
  deterministic: "原文边界",
  settled_fallback: "系统补偿",
  simulated: "模拟排版",
  unknown: "来源未知",
  temporary: "临时排版",
} satisfies Record<LayoutSource, string>;

export interface ReadingSentence extends Segment {
  /** 原始 ASR 分片不变。估计时间只用于回放。 */
  timing?: "sentence" | "nearby";
  sourceIds: string[];
  layoutSources: LayoutSource[];
  firstSource: Segment;
  lastSource: Segment;
  sourceOffset: number;
  paragraphEnd: boolean;
  semanticEnd: boolean;
  complete: boolean;
}

export interface TranscriptParagraph {
  start_ms: number;
  lines: ReadingSentence[];
}

const preferredParagraphCharacters = 240;
const minimumPreferredCharacters = 120;
const preferredParagraphSentences = 6;
const preferredParagraphMs = 90_000;
const maxParagraphCharacters = 350;
const maxParagraphMs = 120_000;

function continuous(previous: Segment, line: Segment, gaps: readonly Gap[]) {
  if (
    line.part_no !== previous.part_no ||
    line.sequence_no !== previous.sequence_no + 1 ||
    line.start_ms < previous.end_ms ||
    !previous.text.trim() ||
    !line.text.trim()
  )
    return false;
  // 音频缺口按相邻片投影。只有旧响应才参考回放和时间轴的混合缺口。
  if (previous.audio_gap_after != null) return !previous.audio_gap_after;
  return !gaps.some(
    (gap) => gap.start_ms < line.end_ms && (gap.end_ms === null || gap.end_ms > previous.start_ms),
  );
}

// 句末标点和后续引号一起结束句子；小数点不能截断数字。
function terminalOffsets(text: string) {
  const points: number[] = [];
  for (const match of text.matchAll(/[。！？!?]+[”’」』）)】]?|(?<!\d)\.(?!\d)|\n+/gu)) {
    points.push(Array.from(text.slice(0, match.index + match[0].length)).length);
  }
  return points;
}

function validatedBreaks(line: Segment, size: number) {
  const item = line.reading_breaks;
  if (!item) return undefined;
  if (
    item.sentence_ends.some(
      (offset, index, ends) =>
        !Number.isInteger(offset) || offset <= (ends[index - 1] ?? 0) || offset > size,
    ) ||
    item.paragraph_ends.some(
      (offset, index, ends) =>
        offset <= (ends[index - 1] ?? 0) || !item.sentence_ends.includes(offset),
    )
  )
    return undefined;
  return item;
}

function wordStart(line: Segment, chars: readonly string[], from: number, until = chars.length) {
  const words = line.word_times;
  if (!words?.length) return undefined;
  const valid = words.filter(
    (word) =>
      Number.isSafeInteger(word.offset) &&
      Number.isSafeInteger(word.until) &&
      word.offset >= 0 &&
      word.offset < word.until &&
      word.start_ms >= line.start_ms &&
      word.start_ms < word.end_ms &&
      word.end_ms <= line.end_ms,
  );
  // 句首只使用可信发声锚点；片头静音也按首个发声起点定位。旧的声学缓存
  // 可能把句号后的引号留在锚点之外，仅接受纯标点/空白衔接，不按字数推算。
  const exact = valid.find((point) => point.offset === from);
  if (exact && exact.until <= until)
    return { start_ms: exact.start_ms, timing: "sentence" as const };
  const boundary = valid
    .filter(
      (point) =>
        point.offset < from &&
        point.until <= from &&
        point.until <= until &&
        from - point.offset <= 3 &&
        /^[。！？!?.…；;，,：:、…”’」』）)】\s]*$/u.test(chars.slice(point.offset, from).join("")),
    )
    .at(-1);
  if (boundary) return { start_ms: boundary.start_ms, timing: "sentence" as const };
  return undefined;
}

export function anchorTime(line: Segment) {
  return wordStart(line, Array.from(line.text), 0)?.start_ms ?? line.start_ms;
}

export function playingSentence(
  sentences: readonly ReadingSentence[],
  source: Segment,
  ms: number,
  preferred?: ReadingSentence,
) {
  const candidates = sentences.filter((sentence) => sentence.sourceIds.includes(source.id));
  const aligned = candidates.filter((s) => s.timing && s.start_ms <= ms && ms < s.end_ms);
  if (preferred && aligned.includes(preferred)) return preferred;
  // 相邻句共用同一可信起点时，保留用户刚选的句子；无法区分两句话的
  // 自动计时不能把选中项抢回上一句。
  if (
    preferred &&
    preferred.sourceIds.includes(source.id) &&
    preferred.start_ms <= ms &&
    ms < preferred.end_ms &&
    aligned.some((sentence) => sentence.start_ms === preferred.start_ms)
  )
    return preferred;
  if (aligned.length) return aligned.find((s) => s.start_ms === aligned.at(-1)?.start_ms);
  if (preferred && !preferred.timing && preferred.sourceIds.includes(source.id)) return preferred;
  return candidates[0]?.timing ? undefined : candidates[0];
}

// 句子可以跨 ASR 片。尚无语义结果时使用句末标点，末尾不完整的片段尽量向后承接。
export function transcriptSentences(lines: readonly Segment[], gaps: readonly Gap[]) {
  const sentences: ReadingSentence[] = [];
  let pending: ReadingSentence | undefined;
  function finish(paragraphEnd: boolean, semanticEnd: boolean, complete: boolean) {
    if (!pending) return;
    if (pending.text.trim()) sentences.push({ ...pending, paragraphEnd, semanticEnd, complete });
    pending = undefined;
  }
  for (const [index, line] of lines.entries()) {
    const previous = lines[index - 1];
    const next = lines[index + 1];
    const chars = Array.from(line.text);
    if (previous && !continuous(previous, line, gaps)) finish(true, false, false);
    const breaks = validatedBreaks(line, chars.length);
    const source = !breaks
      ? "temporary"
      : breaks.simulated
        ? "simulated"
        : (breaks.source ?? "unknown");
    const terminals = terminalOffsets(line.text);
    const offsets = breaks ? [...breaks.sentence_ends] : [...terminals];
    const canContinue = !!next && continuous(line, next, gaps);
    // 旧响应没有音频连续性证据时，保留无标点短句的临时展示方式。
    const unfinishedTail =
      (terminals.length > 0 && terminals.at(-1) !== chars.length) ||
      /(?:因为|所以|如果|但是|然后|以及|包括|接下来|的|把|将|和|与|在|是|为|到|从|关于|对于|而且|或者|比如|例如|其中|一个)[，,\s]*$/u.test(
        line.text,
      );
    const fallbackEnd =
      !canContinue ||
      (!breaks &&
        line.audio_gap_after == null &&
        !unfinishedTail &&
        (!terminalOffsets(next.text).length || next.start_ms - line.end_ms > 1500));
    if (fallbackEnd && !offsets.includes(chars.length)) offsets.push(chars.length);
    offsets.sort((a, b) => a - b);
    const ends = offsets.includes(chars.length) ? offsets : [...offsets, chars.length];
    let start = 0;
    for (const end of ends) {
      const text = chars.slice(start, end).join("");
      if (!pending) {
        const priorSentence = sentences.at(-1);
        const estimated = wordStart(line, chars, start, end);
        const anchor =
          estimated && (!priorSentence || estimated.start_ms >= priorSentence.start_ms)
            ? estimated
            : undefined;
        const fallback = Math.max(line.start_ms, priorSentence?.start_ms ?? 0);
        pending = {
          ...line,
          ...anchor,
          ...(!anchor && fallback > line.start_ms ? { timing: "nearby" as const } : {}),
          start_ms: anchor?.start_ms ?? fallback,
          id: start === 0 ? line.id : `${line.id}:${start}`,
          text,
          sourceIds: [line.id],
          layoutSources: [source],
          firstSource: line,
          lastSource: line,
          sourceOffset: start,
          paragraphEnd: false,
          semanticEnd: false,
          complete: false,
        };
      } else {
        pending.text += text;
        if (pending.lastSource.id !== line.id) pending.sourceIds.push(line.id);
        if (!pending.layoutSources.includes(source)) pending.layoutSources.push(source);
        pending.lastSource = line;
        pending.end_ms = line.end_ms;
      }
      start = end;
      if (offsets.includes(end)) {
        // 跨片句以句末所在分片的实际断点为准，分页末尾可能只是网页暂时收句。
        const selected = !!breaks?.sentence_ends.includes(end);
        if (!selected && !pending.layoutSources.includes("temporary"))
          pending.layoutSources.push("temporary");
        finish(
          !!breaks?.paragraph_ends.includes(end) ||
            (end === chars.length && !canContinue && (!!next || line.audio_gap_after === true)),
          selected && source === "model" && breaks?.simulated === false,
          // 必选中断也会进入 sentence_ends，不能据此把半句标成完整句。
          terminals.includes(end),
        );
      }
    }
  }
  finish(false, false, false);
  // 相邻句首只划分跟随高亮区间，不能将其作为发音结束证据。
  let next: ReadingSentence | undefined;
  for (let i = sentences.length - 1; i >= 0; i--) {
    const sentence = sentences[i];
    if (!sentence) continue;
    const after = sentences[i + 1];
    if (after && after.start_ms > sentence.start_ms) next = after;
    if (next && next.start_ms > sentence.start_ms && next.firstSource.id === sentence.lastSource.id)
      sentence.end_ms = next.start_ms;
  }
  return sentences;
}

export function groupTranscript(sentences: readonly ReadingSentence[], gaps: readonly Gap[]) {
  const groups: TranscriptParagraph[] = [];
  let characters = 0;
  for (const [index, line] of sentences.entries()) {
    const length = Array.from(line.text).length;
    const previous = sentences[index - 1];
    const group = groups.at(-1);
    const first = group?.lines[0];
    const sameSource = previous?.lastSource.id === line.firstSource.id;
    const adjacent =
      previous && (sameSource || continuous(previous.lastSource, line.firstSource, gaps));
    // 已发布 AI 断点优先。没有 AI 结果时，软长度限制也只在句子之间生效。
    const fallbackSplit =
      previous &&
      !previous.semanticEnd &&
      group &&
      first &&
      (characters + length > preferredParagraphCharacters ||
        (characters >= minimumPreferredCharacters &&
          group.lines.length >= preferredParagraphSentences) ||
        line.end_ms - first.start_ms > preferredParagraphMs ||
        (!sameSource &&
          previous.lastSource.audio_gap_after == null &&
          line.start_ms - previous.end_ms > 1500));
    if (!group || !adjacent || previous.paragraphEnd || fallbackSplit) {
      groups.push({ start_ms: line.start_ms, lines: [line] });
      characters = length;
    } else {
      group.lines.push(line);
      characters += length;
    }
  }
  return groups.flatMap(limitParagraphLength);
}

// AI 段落保留语义边界；只有超长时才在已有完整句子之间重新排版。
function limitParagraphLength(paragraph: TranscriptParagraph): TranscriptParagraph[] {
  let remainingCharacters = paragraph.lines.reduce(
    (total, line) => total + Array.from(line.text).length,
    0,
  );
  const end = paragraph.lines.at(-1)?.end_ms ?? paragraph.start_ms;
  if (remainingCharacters <= maxParagraphCharacters && end - paragraph.start_ms <= maxParagraphMs)
    return [paragraph];

  const groups: TranscriptParagraph[] = [];
  let group: TranscriptParagraph | undefined;
  let characters = 0;
  for (const line of paragraph.lines) {
    const length = Array.from(line.text).length;
    if (group) {
      const duration = line.end_ms - group.start_ms;
      const remainingIsLong =
        remainingCharacters > maxParagraphCharacters || end - group.start_ms > maxParagraphMs;
      const preferredSplit =
        remainingIsLong &&
        ((characters >= minimumPreferredCharacters &&
          (characters + length > preferredParagraphCharacters ||
            group.lines.length >= preferredParagraphSentences)) ||
          (group.lines.length >= 3 && duration > preferredParagraphMs));
      if (
        characters + length > maxParagraphCharacters ||
        duration > maxParagraphMs ||
        preferredSplit
      ) {
        remainingCharacters -= characters;
        group = undefined;
      }
    }
    if (!group) {
      group = { start_ms: line.start_ms, lines: [] };
      groups.push(group);
      characters = 0;
    }
    group.lines.push(line);
    characters += length;
  }
  return groups;
}

// 字面关键词搜索与标记共用同一正则，大小写不敏感。
export function keywordPattern(keyword: string) {
  return new RegExp(keyword.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu");
}
