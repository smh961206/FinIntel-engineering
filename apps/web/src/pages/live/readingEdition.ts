import type { ApiSchemas } from "../../api/client";
import { keywordPattern, type ReadingSentence, type TranscriptParagraph } from "./transcriptGroups";

type Segment = ApiSchemas["TranscriptSegment"];

export const editions = [
  ["corrected", "校对稿"],
  ["raw", "原稿"],
  ["compare", "修改对照"],
] as const;
export type Edition = (typeof editions)[number][0];

export interface ReadingChoice {
  line: ReadingSentence;
  raw: boolean;
}

// 保留空片阻断合句。原稿和校对稿有不同的码点、发声位置与模型断点。
export function originalSegments(lines: readonly Segment[]): Segment[] {
  return lines.map((line) => ({
    ...line,
    text: line.corrected_version_id ? (line.raw_text ?? "") : line.text,
    word_times: (line.corrected_version_id ? line.raw_word_times : line.word_times) ?? [],
    reading_breaks: null,
  }));
}

// 重放与高亮必须使用相同的 Unicode 码点区间。不能用 UTF-16 下标推移句首。
export function verifiedEdits(line: Segment) {
  const proof = line.correction_evidence;
  if (!line.raw_text?.trim() || !proof) return undefined;
  if (proof.source === "legacy" && (proof.edits.length || proof.uncertain_terms.length))
    return undefined;
  const raw = Array.from(line.raw_text);
  const edits = [...proof.edits].sort((a, b) => a.start - b.start);
  const rebuilt: string[] = [];
  let at = 0;
  for (const { start, end, original, replacement } of edits) {
    if (
      !Number.isSafeInteger(start) ||
      !Number.isSafeInteger(end) ||
      start < at ||
      end <= start ||
      end > raw.length ||
      raw.slice(start, end).join("") !== original
    )
      return undefined;
    rebuilt.push(raw.slice(at, start).join(""), replacement);
    at = end;
  }
  rebuilt.push(raw.slice(at).join(""));
  return rebuilt.join("") === line.text ? edits : undefined;
}

export function translateOffset(
  line: Segment,
  offset: number,
  toRaw: boolean,
  sentenceEnd?: number,
) {
  if (!line.corrected_version_id || line.text === line.raw_text) return offset;
  const edits = verifiedEdits(line);
  if (!edits) return undefined;
  let shift = 0;
  let cursor = offset;
  for (const { start, end, replacement } of edits) {
    const size = Array.from(replacement).length;
    const begin = toRaw ? start + shift : start;
    const limit = toRaw ? begin + size : end;
    if (cursor < begin) break;
    if (cursor < limit) {
      if (toRaw) return start;
      if (size) return start + shift;
      // 连续删除的区间可能共同覆盖整句，不能把选中状态交给下一句。
      if (sentenceEnd !== undefined && sentenceEnd <= end) return null;
      cursor = end;
    }
    shift += size - (end - start);
  }
  return cursor + (toRaw ? -shift : shift);
}

export function editionSentence(
  choice: ReadingChoice,
  raw: boolean,
  sentences: readonly ReadingSentence[],
  sources: ReadonlyMap<string, Segment>,
  fallback = false,
) {
  const { line } = choice;
  const source = sources.get(line.firstSource.id);
  if (!source || source.raw_version_id !== line.firstSource.raw_version_id) return undefined;
  if (!choice.raw && source.corrected_version_id !== line.firstSource.corrected_version_id)
    return undefined;
  if (raw === choice.raw) return sentences.find((item) => item.id === line.id);
  const candidates = sentences.filter((item) => item.sourceIds.includes(source.id));
  const offset = translateOffset(
    source,
    line.sourceOffset,
    raw,
    line.sourceOffset + Array.from(line.text).length,
  );
  if (offset === null) return fallback ? candidates[0] : undefined;
  if (offset !== undefined) {
    return (
      candidates
        .filter((item) => item.firstSource.id === source.id && item.sourceOffset <= offset)
        .at(-1) ?? candidates[0]
    );
  }
  const same = candidates.filter((item) => item.text === line.text);
  // 缺少修改记录时只允许同一片内唯一同文句命中。滚动位置可以回到分片，选中状态不能猜。
  return same.length === 1 ? same[0] : fallback ? candidates[0] : undefined;
}

// 同一处关键词在拆句、合句后可能同时改变句首、来源和句内序号。
// 仅在切换版本时从正则的 UTF-16 下标换算到原分片码点，再核对目标正文。
export function editionSearchHit(
  choice: ReadingChoice & { occurrence: number },
  keyword: string,
  raw: boolean,
  sentences: readonly ReadingSentence[],
  sources: ReadonlyMap<string, Segment>,
) {
  const pattern = keywordPattern(keyword);
  const match = Array.from(choice.line.text.matchAll(pattern))[choice.occurrence];
  if (!match) return;
  const length = (source: Segment, original: boolean) =>
    Array.from(original && source.corrected_version_id ? (source.raw_text ?? "") : source.text)
      .length;
  let point = choice.line.sourceOffset + Array.from(choice.line.text.slice(0, match.index)).length;
  for (const id of choice.line.sourceIds) {
    const source = sources.get(id);
    if (!source) return;
    const size = length(source, choice.raw);
    if (point >= size) {
      point -= size;
      continue;
    }
    const translated = translateOffset(source, point, raw, point + 1);
    if (translated == null) return;
    for (const line of sentences) {
      if (!line.sourceIds.includes(id)) continue;
      let index = translated - line.sourceOffset;
      for (const previous of line.sourceIds) {
        if (previous === id) break;
        const segment = sources.get(previous);
        if (!segment) return;
        index += length(segment, raw);
      }
      if (index < 0) return;
      const chars = Array.from(line.text);
      if (index >= chars.length) continue;
      const start = chars.slice(0, index).join("").length;
      const occurrence = Array.from(line.text.matchAll(pattern)).findIndex(
        (hit) => hit.index === start,
      );
      if (occurrence >= 0) return { lineId: line.id, occurrence };
      return;
    }
    return;
  }
}

export function comparisonSources(
  paragraphs: readonly TranscriptParagraph[],
  sources: ReadonlyMap<string, Segment>,
) {
  const seen = new Set<string>();
  const groups = new Map<TranscriptParagraph, Segment[]>();
  for (const paragraph of paragraphs) {
    const group: Segment[] = [];
    for (const line of paragraph.lines) {
      for (const id of line.sourceIds) {
        const entry = sources.get(id);
        if (entry?.corrected_version_id && !seen.has(id)) {
          group.push(entry);
          seen.add(id);
        }
      }
    }
    if (group.length) groups.set(paragraph, group);
  }
  return groups;
}
