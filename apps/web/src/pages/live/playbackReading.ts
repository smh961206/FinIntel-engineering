import type { ApiSchemas } from "../../api/client";
import { indexSentences } from "./subtitleTracks";
import type { ReadingSentence } from "./transcriptGroups";

function firstAfter(sorted: readonly number[], ms: number) {
  let low = 0;
  let high = sorted.length;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if ((sorted[mid] ?? Infinity) <= ms) low = mid + 1;
    else high = mid;
  }
  return low;
}

// lines 已按起点排序。用前缀最大终点处理互相覆盖的分片，保留原有首个命中与手选优先。
export function playbackReading(
  lines: readonly ApiSchemas["TranscriptSegment"][],
  sentences: readonly ReadingSentence[],
) {
  let end = 0;
  const ends = lines.map((line) => (end = Math.max(end, line.end_ms)));
  const times = new Set<number>();
  for (const row of [...lines, ...sentences]) {
    times.add(row.start_ms);
    times.add(row.end_ms);
  }
  const boundaries = [...times].sort((a, b) => a - b);
  return {
    bySource: indexSentences(sentences),
    nextBoundary: (ms: number) => boundaries[firstAfter(boundaries, ms)],
    sourceAt(ms: number | null, preferred?: ReadingSentence) {
      if (ms === null) return;
      const start = firstAfter(ends, ms);
      const first = lines[start];
      if (!first || first.start_ms > ms) return;
      if (preferred) {
        for (let i = start; i < lines.length; i++) {
          const line = lines[i];
          if (!line || line.start_ms > ms) break;
          if (line.end_ms > ms && preferred.sourceIds.includes(line.id)) return line;
        }
      }
      return first;
    },
  };
}
