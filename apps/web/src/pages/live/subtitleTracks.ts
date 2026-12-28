import type { ApiSchemas } from "../../api/client";
import { originalSegments } from "./readingEdition";
import { covers } from "./playbackTime";
import { playingSentence, transcriptSentences, type ReadingSentence } from "./transcriptGroups";

type Segment = ApiSchemas["TranscriptSegment"];
type Gaps = Parameters<typeof transcriptSentences>[1];

// 跨片句在每个来源分片都可命中。建轨时建一次索引，播放时只检查当前片。
export function indexSentences(sentences: readonly ReadingSentence[]) {
  const bySource = new Map<string, ReadingSentence[]>();
  for (const sentence of sentences) {
    for (const id of sentence.sourceIds) {
      const group = bySource.get(id);
      if (group) group.push(sentence);
      else bySource.set(id, [sentence]);
    }
  }
  return bySource;
}

// 同片只对齐了部分句首时，未对齐的邻句会共用一个播放区间。
// 限于当前稿和当前分片，从已有边界取出完整文字，不根据字数推算时间。
function captionText(
  track: ReadingSentence[],
  current: ReadingSentence | undefined,
  chosen: ReadingSentence | undefined,
  fragment: string | null | undefined,
) {
  if (!current || current === chosen || track.length < 2) return current?.text;
  if (track.every((item) => !item.timing)) return fragment;
  const first = track.findIndex((item) => item.start_ms === current.start_ms);
  const next = track[first + 1];
  if (!next || next.start_ms !== current.start_ms) return current.text;
  const after = track.find((item) => item.start_ms > current.start_ms);
  const start = first > 0 ? (track[first]?.sourceOffset ?? 0) : 0;
  return fragment && Array.from(fragment).slice(start, after?.sourceOffset).join("");
}

export function buildSubtitleTracks(lines: readonly Segment[], gaps: Gaps) {
  const sources = new Map(lines.map((line) => [line.id, line]));
  const raw = indexSentences(transcriptSentences(originalSegments(lines), gaps));
  const corrected = indexSentences(
    transcriptSentences(
      lines.map((line) => (line.corrected_version_id ? line : { ...line, text: "" })),
      gaps,
    ),
  );

  return (sourceId: string, ms: number, preferred?: ReadingSentence, preferOriginal = false) => {
    const source = sources.get(sourceId);
    if (
      !source ||
      !covers(source, ms) ||
      gaps.some((gap) => gap.start_ms <= ms && (gap.end_ms === null || ms < gap.end_ms))
    )
      return { raw: undefined, corrected: undefined, sourceKey: "" };
    // 同片多句只有分片起点时，用户选句优先。只对读的是同一版本的轨道应用字位。
    const inTrack = (
      track: ReadingSentence[],
      sameVersion: boolean,
      fragment: string | null | undefined,
    ) => {
      const chosen =
        sameVersion && preferred
          ? track.find(
              (sentence) =>
                sentence.firstSource.id === preferred.firstSource.id &&
                sentence.sourceOffset === preferred.sourceOffset &&
                sentence.firstSource.raw_version_id === preferred.firstSource.raw_version_id &&
                sentence.firstSource.corrected_version_id ===
                  preferred.firstSource.corrected_version_id,
            )
          : undefined;
      const sentence = playingSentence(track, source, ms, chosen);
      const text = captionText(track, sentence, chosen, fragment);
      return { sentence, text: text?.replace(/\s+/gu, " ").trim() || undefined };
    };
    const rawText = source.corrected_version_id ? source.raw_text : source.text;
    const { sentence: original, text: rawCaption } = inTrack(
      raw.get(sourceId) ?? [],
      preferOriginal || !source.corrected_version_id,
      rawText,
    );
    const correctedTrack = corrected.get(sourceId) ?? [];
    const { sentence: revised, text: correctedCaption } = inTrack(
      correctedTrack,
      !preferOriginal && !!source.corrected_version_id,
      source.text,
    );
    // 仅原稿本片可信句首能推进替换边界，迟到的校对、临时收句不会改变键。
    const sourceKey =
      original?.timing === "sentence" &&
      original.firstSource.id === sourceId &&
      original.sourceOffset > 0
        ? sourceId + ":" + String(original.start_ms)
        : sourceId;
    // 校对首句尚未开始时，不用只有分片时间的原稿填补片头。原稿自己的句首仍独立有效。
    const first = correctedTrack[0];
    const beforeSpeech =
      !preferOriginal &&
      !original?.timing &&
      first?.timing === "sentence" &&
      first.firstSource.id === sourceId &&
      ms < first.start_ms;
    return {
      raw: beforeSpeech ? undefined : rawCaption,
      corrected: correctedCaption,
      sourceKey,
      rawVersion: source.raw_version_id,
      revision: source.corrected_version_id,
      correctedStart: revised?.timing === "sentence" ? revised.start_ms : undefined,
    };
  };
}

export type SubtitleCue = ReturnType<ReturnType<typeof buildSubtitleTracks>> & {
  pending?: { revision: string; start: number | undefined };
};

export function advanceSubtitle(
  previous: SubtitleCue | undefined,
  next: SubtitleCue | undefined,
  running: boolean,
) {
  if (
    !previous ||
    !next ||
    previous.sourceKey !== next.sourceKey ||
    previous.rawVersion !== next.rawVersion
  )
    return next;
  // 同版分页可能补全半句，同时到达的校对仍需等到句界。失去原稿、暂停或换源立即重算。
  if (
    running &&
    next.revision &&
    next.revision !== previous.revision &&
    next.corrected &&
    (previous.raw || previous.corrected) &&
    (!previous.raw || next.raw)
  ) {
    if (previous.pending?.revision === next.revision) {
      return previous.pending.start === next.correctedStart ? previous : next;
    }
    return { ...previous, pending: { revision: next.revision, start: next.correctedStart } };
  }
  if (
    !previous.pending &&
    previous.revision === next.revision &&
    previous.correctedStart === next.correctedStart &&
    previous.raw === next.raw &&
    previous.corrected === next.corrected
  )
    return previous;
  return next;
}
