import { useMemo, useState } from "react";
import { Play } from "lucide-react";

import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { SearchInput } from "../../components/ui/search-input";
import { anchorTime } from "./transcriptGroups";
import { offset } from "./playbackTime";

type Summary = ApiSchemas["LiveTranscriptSummary"];
type Citation = Summary["citations"][number];

const reasons: Record<string, string> = {
  DISCONNECT: "断流",
  MEDIA_GAP: "录制间隔",
  AUDIO_MISSING: "音频缺失",
  ASR_MISSING: "转写缺失",
  CORRECTION_MISSING: "未校对",
  TAIL_UNVERIFIED: "尾段待核验",
};

export function LiveSummary({
  summary,
  sources,
  canSeek,
  onSeek,
}: {
  summary: Summary;
  sources?: ReadonlyMap<string, ApiSchemas["TranscriptSegment"]>;
  canSeek?: (ms: number) => boolean;
  onSeek?: (ms: number) => void;
}) {
  const [search, setSearch] = useState("");
  const query = search.trim().toLowerCase();
  const citations = useMemo(() => {
    const rows = new Map<string, Citation | null>();
    for (const row of summary.citations)
      rows.set(row.anchor_id, rows.has(row.anchor_id) ? null : row);
    return rows;
  }, [summary]);
  function seekTime(line: Citation) {
    const source = sources?.get(line.anchor_id);
    return source &&
      source.raw_version_id === line.raw_version_id &&
      source.corrected_version_id === line.corrected_version_id &&
      source.start_ms === line.start_ms &&
      source.end_ms === line.end_ms
      ? anchorTime(source)
      : line.start_ms;
  }
  const blocks = [summary.brief, ...summary.sections]
    .map((block, index) => ({
      ...block,
      index,
      lines: block.anchor_ids.map((id) => citations.get(id)),
    }))
    .filter(
      (block) =>
        !query ||
        [
          block.heading,
          block.text,
          ...block.lines.flatMap((line) => (line ? [line.raw_text, line.text] : [])),
        ].some((text) => text.toLowerCase().includes(query)),
    );
  return (
    <article className="min-w-0 space-y-5 px-4 py-4 text-sm leading-6 text-ink [overflow-wrap:anywhere] sm:px-6">
      <header className="space-y-2">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
          {summary.simulated && (
            <span className="rounded bg-accent-soft px-2 py-1 font-medium text-accent">
              离线样本
            </span>
          )}
          <span className={summary.partial ? "text-warning" : "text-success"}>
            {summary.partial ? "部分完成" : "已完成"}
          </span>
          <span>
            转写覆盖{" "}
            {summary.transcribed_bps === null
              ? "未知"
              : (summary.transcribed_bps / 100).toFixed(2) + "%"}
          </span>
          <span title={summary.version}>版本 {summary.version.slice(0, 8)}</span>
        </div>
        <h2 className="text-xl font-semibold tracking-tight">{summary.title}</h2>
        {summary.limitations.map((text, i) => (
          <p key={i} className="text-xs leading-5 text-muted">
            {text}
          </p>
        ))}
        {summary.gaps.length > 0 && (
          <details className="text-xs text-secondary">
            <summary className="cursor-pointer py-1 font-medium text-warning">
              查看缺失范围（{summary.gaps.length}）
            </summary>
            <ul className="mt-1 max-h-48 overflow-auto rounded-lg bg-surface-muted p-3">
              {summary.gaps.map((gap, i) => (
                <li key={i} className="flex flex-wrap justify-between gap-1 py-1">
                  <span>{reasons[gap.reason] ?? gap.reason}</span>
                  <span className="tabular-nums">
                    {offset(gap.start_ms, true)} –{" "}
                    {gap.end_ms === null ? "未知" : offset(gap.end_ms, true)}
                  </span>
                </li>
              ))}
            </ul>
          </details>
        )}
      </header>
      <SearchInput
        type="search"
        label="搜索总结和引用原文"
        placeholder="搜索总结和引用原文"
        value={search}
        onChange={setSearch}
      />
      {!blocks.length && (
        <p role="status" className="text-muted">
          未找到相关章节或原文。
        </p>
      )}
      {blocks.map(({ heading, text, lines, index }) => (
        <section
          key={index}
          className={index === 0 ? "rounded-xl bg-accent-soft p-4" : "border-t border-border pt-4"}
        >
          <h3 className="mb-1.5 text-base font-semibold">{heading}</h3>
          <p className="whitespace-pre-wrap text-secondary">{text}</p>
          <div className="mt-2 space-y-1">
            {lines.map((line, i) =>
              line ? (
                <details key={line.anchor_id} className="rounded-lg text-[13px]">
                  <summary className="w-fit cursor-pointer font-medium text-accent tabular-nums">
                    原文 {offset(line.start_ms, true)} – {offset(line.end_ms, true)}
                  </summary>
                  <div className="my-2 space-y-1 rounded-lg border border-border bg-surface p-3">
                    <p className="text-xs text-muted">分片原稿</p>
                    <p>{line.raw_text}</p>
                    {line.corrected_version_id && (
                      <>
                        <p className="mt-2 text-xs text-muted">冻结校对稿</p>
                        <p>{line.text}</p>
                      </>
                    )}
                    {onSeek && canSeek?.(seekTime(line)) ? (
                      <Button variant="ghost" size="compact" onClick={() => onSeek(seekTime(line))}>
                        <Play aria-hidden />
                        定位录像
                        {seekTime(line) !== line.start_ms
                          ? " · 约 " + offset(seekTime(line), true)
                          : ""}
                      </Button>
                    ) : (
                      <p className="text-xs text-muted">此处暂无可回放录像</p>
                    )}
                  </div>
                </details>
              ) : (
                <p key={i} role="alert" className="text-warning">
                  原文引用缺失或不唯一，无法定位。
                </p>
              ),
            )}
          </div>
        </section>
      ))}
    </article>
  );
}
