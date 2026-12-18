import type { ApiSchemas } from "../../api/client";

type Segment = ApiSchemas["TranscriptSegment"];
type Gap = { start_ms: number; end_ms: number | null };

// 只折叠视觉上相邻的段头，不合并文本、锚点，亦不推断说话人身份。
export function transcriptContinuations(lines: readonly Segment[], gaps: readonly Gap[]) {
  const continuations = new Set<string>();
  let start = 0;
  let characters = 0;
  for (const [index, line] of lines.entries()) {
    const previous = lines[index - 1];
    const first = lines[start];
    if (
      previous &&
      first &&
      line.part_no === previous.part_no &&
      line.sequence_no === previous.sequence_no + 1 &&
      line.start_ms >= previous.end_ms &&
      line.start_ms - previous.end_ms <= 1500 &&
      index - start < 4 &&
      line.end_ms - first.start_ms <= 90_000 &&
      characters + line.text.length <= 240 &&
      !gaps.some(
        (gap) =>
          gap.start_ms < line.end_ms && (gap.end_ms === null || gap.end_ms > previous.start_ms),
      )
    ) {
      continuations.add(line.id);
    } else {
      start = index;
      characters = 0;
    }
    characters += line.text.length;
  }
  return continuations;
}
