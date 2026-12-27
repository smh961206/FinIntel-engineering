import { useMemo } from "react";
import type { ApiSchemas } from "../../api/client";
import { useTabState } from "../../stores/tabState";
import { comparisonSources, editions, originalSegments, type Edition } from "./readingEdition";
import { transcriptSentences, groupTranscript } from "./transcriptGroups";

export function useTranscriptEdition(
  lines: ApiSchemas["TranscriptSegment"][],
  gaps: Parameters<typeof transcriptSentences>[1],
) {
  const [savedEdition, setEdition] = useTabState<Edition>("live.reading.edition", "corrected");
  const edition = editions.some(([value]) => value === savedEdition) ? savedEdition : "corrected";
  const raw = edition === "raw";
  const sources = useMemo(() => new Map(lines.map((line) => [line.id, line])), [lines]);
  const readingLines = useMemo(() => (raw ? originalSegments(lines) : lines), [raw, lines]);
  const sentences = useMemo(() => transcriptSentences(readingLines, gaps), [readingLines, gaps]);
  const paragraphs = useMemo(() => groupTranscript(sentences, gaps), [sentences, gaps]);
  const comparisons = useMemo(
    () => (edition === "compare" ? comparisonSources(paragraphs, sources) : null),
    [edition, paragraphs, sources],
  );
  const rows = useMemo(() => {
    if (!raw) return paragraphs;
    const missing = readingLines
      .filter((item) => !item.text.trim())
      .map((item) => ({ missing: item.id, start_ms: item.start_ms }));
    return missing.length
      ? [...paragraphs, ...missing].sort((a, b) => a.start_ms - b.start_ms)
      : paragraphs;
  }, [paragraphs, raw, readingLines]);
  const hasCorrections = useMemo(() => lines.some((line) => !!line.corrected_version_id), [lines]);
  const mixed = useMemo(
    () => hasCorrections && lines.some((line) => !line.corrected_version_id),
    [lines, hasCorrections],
  );
  const copyLines = useMemo(
    () =>
      sentences.some((line) => line.timing)
        ? sentences
        : readingLines.filter((line) => line.text.trim()),
    [sentences, readingLines],
  );
  const missingRaw = raw && rows.length > paragraphs.length;
  return {
    edition,
    setEdition,
    raw,
    sources,
    rows,
    sentences,
    paragraphs,
    comparisons,
    hasCorrections,
    mixed,
    missingRaw,
    copyLines,
  };
}
