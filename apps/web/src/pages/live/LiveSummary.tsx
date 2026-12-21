import { useMemo, useState } from "react";
import { Play, Sparkles } from "lucide-react";

import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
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
  const [manual, setManual] = useState<string | null>(null);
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
  const { brief, sections } = summary;
  const status = summary.partial ? "部分完成" : "已完成";
  const coverage =
    "转写覆盖 " +
    (summary.transcribed_bps === null ? "未知" : (summary.transcribed_bps / 100).toFixed(2) + "%");
  function copyText() {
    return [
      summary.title,
      [summary.simulated && "离线样本", status, coverage, "版本 " + summary.version.slice(0, 8)]
        .filter(Boolean)
        .join(" · "),
      ...summary.limitations,
      ...summary.gaps.map(gapRange),
      brief.heading + "\n" + brief.text,
      ...sections.map((block, i) => sectionTitle(i, block.heading) + "\n" + block.text),
    ].join("\n\n");
  }
  function references(block: Summary["brief"]) {
    const lines = block.anchor_ids.map((id) => citations.get(id));
    if (!lines.length) return null;
    const list = (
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
    );
    return lines.length === 1 ? (
      list
    ) : (
      <details className="mt-1 text-xs text-secondary">
        <summary className="w-fit cursor-pointer py-1 text-accent">
          查看原文引用（{lines.length}）
        </summary>
        {list}
      </details>
    );
  }
  return (
    <article className="@container min-w-0 space-y-5 px-4 pb-6 text-sm leading-6 text-ink [overflow-wrap:anywhere] sm:px-6">
      <div className="sticky top-0 z-10 flex items-center justify-between bg-surface py-1.5 text-xs text-secondary">
        <span className="flex items-center gap-2">
          <Sparkles aria-hidden className="size-4 text-accent" />
          模板：<strong className="border-b border-dotted border-accent text-ink">图文总结</strong>
        </span>
        <CopyValue compact label="整场总结" value={copyText} onBlocked={setManual} />
      </div>
      <ManualCopy text={manual} close={() => setManual(null)} />
      <header className="space-y-2">
        <h2 className="text-xl font-semibold tracking-tight">{summary.title}</h2>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
          {summary.simulated && (
            <span className="rounded bg-accent-soft px-2 py-1 font-medium text-accent">
              离线样本
            </span>
          )}
          <span className={summary.partial ? "text-warning" : "text-success"}>{status}</span>
          <span>{coverage}</span>
          <span title={summary.version}>版本 {summary.version.slice(0, 8)}</span>
        </div>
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
                <li key={i} className="py-1 tabular-nums">
                  {gapRange(gap)}
                </li>
              ))}
            </ul>
          </details>
        )}
      </header>
      <section className="border-t-2 border-accent bg-accent-soft px-4 py-3">
        <h3 className="mb-2 border-b border-dotted border-accent/40 pb-2 font-semibold text-accent">
          {brief.heading}
        </h3>
        <ul className="list-disc space-y-1 pl-4 text-secondary marker:text-accent">
          {brief.text
            .split(/\n+/)
            .filter(Boolean)
            .map((line, i) => (
              <li key={i}>{line}</li>
            ))}
        </ul>
        {references(brief)}
      </section>
      {sections.length > 0 && <Overview sections={sections} />}
      {sections.length > 0 && (
        <div className="space-y-5 border-t border-border pt-5">
          {sections.map((block, i) => (
            <section key={i} className="space-y-2">
              <h3 className="text-base font-semibold">{sectionTitle(i, block.heading)}</h3>
              <p className="whitespace-pre-wrap text-secondary">{block.text}</p>
              {references(block)}
            </section>
          ))}
        </div>
      )}
    </article>
  );
}

function gapRange(gap: Summary["gaps"][number]) {
  return (
    (reasons[gap.reason] ?? gap.reason) +
    " " +
    offset(gap.start_ms, true) +
    " – " +
    (gap.end_ms === null ? "未知" : offset(gap.end_ms, true))
  );
}

function sectionTitle(index: number, heading: string) {
  const digits = "〇一二三四五六七八九";
  const n = index + 1;
  const label =
    n < 10
      ? digits.charAt(n)
      : n < 100
        ? (n < 20 ? "" : digits.charAt(Math.floor(n / 10))) +
          "十" +
          (n % 10 ? digits.charAt(n % 10) : "")
        : String(n);
  return label + "、" + heading;
}

// 概览只取已有正文首句，不按字数截断数字、引语或观点。
function lead(text: string) {
  return text.trim().split(/(?<=[。！？])(?=[^”’」』）])|\n/u, 1)[0];
}

function Overview({ sections }: { sections: Summary["sections"] }) {
  if (sections.length < 2) return null;
  const third = sections[2];
  return (
    <div className="space-y-5 text-[13px] leading-6">
      <section>
        <h3 className="mb-2.5 text-sm font-semibold">重点话题</h3>
        <div className="grid gap-2 @min-[24rem]:grid-cols-2">
          {sections.slice(0, 2).map((block, i) => (
            <div
              key={i}
              className={
                i === 0
                  ? "border-t-2 border-emerald-500/60 bg-emerald-500/5 px-4 py-3 text-emerald-800 dark:text-emerald-300"
                  : "border-t-2 border-orange-500/60 bg-orange-500/5 px-4 py-3 text-orange-800 dark:text-orange-300"
              }
            >
              <h4 className="mb-2 flex items-baseline gap-2 border-b border-dotted border-current/30 pb-2 font-semibold">
                <span className="rounded-xs bg-current px-1 text-[11px] leading-4">
                  <span className="text-surface">0{i + 1}</span>
                </span>
                {block.heading}
              </h4>
              <ul className="list-disc pl-4">
                <li>{lead(block.text)}</li>
              </ul>
            </div>
          ))}
        </div>
      </section>
      {third && (
        <section>
          <h3 className="mb-2.5 text-sm font-semibold">{third.heading}</h3>
          <ul className="list-disc bg-surface-muted py-3 pr-4 pl-8 text-secondary">
            <li>{lead(third.text)}</li>
          </ul>
        </section>
      )}
      {sections.length > 3 && (
        <section>
          <h3 className="mb-2.5 text-sm font-semibold">其他话题</h3>
          <table
            aria-label="其他话题"
            className="data-table w-full table-fixed border-y border-t-secondary border-b-border text-left"
          >
            <thead>
              <tr>
                <th scope="col" className="w-1/3 p-2 font-semibold">
                  话题
                </th>
                <th scope="col" className="p-2 font-semibold">
                  内容摘录
                </th>
              </tr>
            </thead>
            <tbody>
              {sections.slice(3).map((block, i) => (
                <tr key={i} className="border-t border-dotted border-border align-top">
                  <th scope="row" className="p-2 font-medium">
                    {block.heading}
                  </th>
                  <td className="p-2 text-secondary">{lead(block.text)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
