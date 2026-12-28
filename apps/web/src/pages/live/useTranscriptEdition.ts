import { useMemo } from "react";
import type { ApiSchemas } from "../../api/client";
import { transcriptSentences, groupTranscript } from "./transcriptGroups";

export function useTranscriptEdition(
  lines: ApiSchemas["TranscriptSegment"][],
  gaps: Parameters<typeof transcriptSentences>[1],
) {
  // 先按分片取最新版，再筛选校对稿。字幕与任务定位仍需所有来源。
  const corrected = useMemo(() => lines.filter((line) => line.corrected_version_id), [lines]);
  const incomplete = corrected.length < lines.length;
  const sentences = useMemo(() => transcriptSentences(corrected, gaps), [corrected, gaps]);
  const paragraphs = useMemo(() => groupTranscript(sentences, gaps), [sentences, gaps]);
  const copyLines = sentences.some((line) => line.timing) ? sentences : corrected;
  const sources = useMemo(() => new Map(corrected.map((line) => [line.id, line])), [corrected]);
  return { corrected, incomplete, sentences, paragraphs, copyLines, sources };
}
