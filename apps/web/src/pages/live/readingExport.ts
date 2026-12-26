import type { ApiSchemas } from "../../api/client";
import { getTranscript } from "../../api/live";
import { readingTopic } from "./digestText";
import { offset } from "./playbackTime";
import type { documentGaps } from "./InlineGaps";

export interface ReadingData {
  session: ApiSchemas["LiveSession"];
  lines: ApiSchemas["TranscriptSegment"][];
  topics: ApiSchemas["TimelineEntry"][];
  gaps: ReturnType<typeof documentGaps>;
  hasMore: boolean;
  panel: "逐字稿" | "时间轴";
}
async function allLines(data: ReadingData, signal: AbortSignal) {
  if (!data.hasMore) return data.lines;
  const seen = new Set<string | null>();
  const lines = new Map<string, ReadingData["lines"][number]>();
  let cursor: string | null = null;
  do {
    if (seen.has(cursor)) throw Error("分页重复");
    seen.add(cursor);
    const page = await getTranscript(data.session.content_id, cursor, signal);
    for (const line of page.items) lines.set(line.id, line);
    cursor = page.next_cursor;
  } while (cursor !== null);
  if (!lines.size) throw Error("暂无正文");
  return [...lines.values()].sort(
    (a, b) => a.start_ms - b.start_ms || a.sequence_no - b.sequence_no,
  );
}

export async function readingText(data: ReadingData, md: boolean, signal: AbortSignal) {
  const { session, panel, topics, gaps } = data;
  const plain = (s: string) => (md ? s.replace(/([\\`*_{}[\]()<>#+.!|~>-])/g, "\\$1") : s);
  const time = (ms: number | null) => (ms === null ? "时间未知" : offset(ms, true));
  const transcript = panel === "逐字稿";
  const rows = transcript
    ? (await allLines(data, signal)).map((l) => time(l.start_ms) + " " + plain(l.text))
    : topics
        .map(readingTopic)
        .map(
          (t) =>
            (md ? "## " : "") +
            time(t.start_ms) +
            " " +
            plain(t.heading) +
            (t.summary ? "\n\n" + plain(t.summary) : ""),
        );
  const missing = (transcript ? gaps.transcript : gaps.topics).map(
    (g) => time(g.start_ms) + " – " + time(g.end_ms) + " " + plain(g.reason),
  );
  return (
    [
      (md ? "# " : "") + panel + " · " + session.id,
      ...rows,
      ...(missing.length ? [(md ? "## " : "") + "缺口", ...missing] : []),
    ].join("\n\n") + "\n"
  );
}

export async function downloadReading(data: ReadingData, md: boolean, signal: AbortSignal) {
  const text = await readingText(data, md, signal);
  signal.throwIfAborted();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([text], { type: md ? "text/markdown;charset=utf-8" : "text/plain;charset=utf-8" }),
  );
  a.download = data.panel + "-" + data.session.id + (md ? ".md" : ".txt");
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}
