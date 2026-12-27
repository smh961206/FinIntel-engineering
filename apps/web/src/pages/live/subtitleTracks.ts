import type { ApiSchemas } from "../../api/client";
import { covers } from "./playbackTime";
import { playingSentence, transcriptSentences, type ReadingSentence } from "./transcriptGroups";

type Segment = ApiSchemas["TranscriptSegment"];
type Gaps = Parameters<typeof transcriptSentences>[1];

// 跨片句在每个来源分片都可命中。建轨时建一次索引，播放时只检查当前片。
function indexSentences(lines: readonly Segment[], gaps: Gaps) {
  const bySource = new Map<string, ReadingSentence[]>();
  for (const sentence of transcriptSentences(lines, gaps)) {
    for (const id of sentence.sourceIds) {
      const group = bySource.get(id);
      if (group) group.push(sentence);
      else bySource.set(id, [sentence]);
    }
  }
  return bySource;
}

export function buildSubtitleTracks(lines: readonly Segment[], gaps: Gaps) {
  const sources = new Map(lines.map((line) => [line.id, line]));
  // 缺稿保留空片，阻断前后文合句。校对的字位、语义断点不能投到原稿。
  const raw = indexSentences(
    lines.map((line) => ({
      ...line,
      text: line.corrected_version_id ? (line.raw_text ?? "") : line.text,
      word_times: (line.corrected_version_id ? line.raw_word_times : line.word_times) ?? [],
      reading_breaks: null,
    })),
    gaps,
  );
  const corrected = indexSentences(
    lines.map((line) => (line.corrected_version_id ? line : { ...line, text: "" })),
    gaps,
  );

  return (sourceId: string, ms: number, preferred?: ReadingSentence) => {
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
      // 同片有多句但没有句首依据时，只能定位到分片。不要把第一句冒充整片的当前句。
      const coarse = !chosen && track.length > 1 && track.every((item) => !item.timing);
      const text = coarse ? fragment : sentence?.text;
      return { sentence, text: text?.replace(/\s+/gu, " ").trim() || undefined };
    };
    const rawText = source.corrected_version_id ? source.raw_text : source.text;
    const { sentence: original, text: rawCaption } = inTrack(
      raw.get(sourceId) ?? [],
      !source.corrected_version_id,
      rawText,
    );
    const { sentence: revised, text: correctedCaption } = inTrack(
      corrected.get(sourceId) ?? [],
      !!source.corrected_version_id,
      source.text,
    );
    // 仅原稿本片可信句首能推进替换边界，迟到的校对、临时收句不会改变键。
    const sourceKey =
      original?.timing === "sentence" &&
      original.firstSource.id === sourceId &&
      original.sourceOffset > 0
        ? sourceId + ":" + String(original.start_ms)
        : sourceId;
    return {
      raw: rawCaption,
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
