import type { ApiSchemas } from "../../api/client";

type Segment = ApiSchemas["TranscriptSegment"];
type Gap = { start_ms: number; end_ms: number | null };

export interface ReadingSentence extends Segment {
  /** 原始 ASR 分片未变，句子时间只能来自这些分片的真实区间。 */
  sourceIds: string[];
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
  return (
    line.part_no === previous.part_no &&
    line.sequence_no === previous.sequence_no + 1 &&
    line.start_ms >= previous.end_ms &&
    !gaps.some(
      (gap) =>
        gap.start_ms < line.end_ms && (gap.end_ms === null || gap.end_ms > previous.start_ms),
    )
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
    const terminals = terminalOffsets(line.text);
    const offsets = breaks ? [...breaks.sentence_ends] : [...terminals];
    const canContinue = !!next && continuous(line, next, gaps);
    // 无标点短句保留既有片界；明显未完的句子在后片有句末标点时继续拼接。
    const unfinishedTail =
      (terminals.length > 0 && terminals.at(-1) !== chars.length) ||
      /(?:因为|所以|如果|但是|然后|以及|包括|接下来|的|把|将|和|与|在|是|为|到|从|关于|对于|而且|或者|比如|例如|其中|一个)[，,\s]*$/u.test(
        line.text,
      );
    const fallbackEnd =
      !canContinue ||
      (!breaks &&
        !unfinishedTail &&
        (!terminalOffsets(next.text).length || next.start_ms - line.end_ms > 1500));
    if (fallbackEnd && !offsets.includes(chars.length)) offsets.push(chars.length);
    offsets.sort((a, b) => a - b);
    const ends = offsets.includes(chars.length) ? offsets : [...offsets, chars.length];
    let start = 0;
    for (const end of ends) {
      const text = chars.slice(start, end).join("");
      if (!pending) {
        pending = {
          ...line,
          id: start === 0 ? line.id : `${line.id}:${start}`,
          text,
          sourceIds: [line.id],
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
        pending.lastSource = line;
        pending.end_ms = line.end_ms;
      }
      start = end;
      if (offsets.includes(end)) {
        finish(
          !!breaks?.paragraph_ends.includes(end) ||
            (end === chars.length && !canContinue && !!next),
          !!breaks && !breaks.simulated,
          !!breaks?.sentence_ends.includes(end) || terminals.includes(end),
        );
      }
    }
  }
  finish(false, false, false);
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
        (!sameSource && line.start_ms - previous.end_ms > 1500));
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
