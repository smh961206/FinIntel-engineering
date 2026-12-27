import type { ApiSchemas } from "../../api/client";

import { offset } from "./playbackTime";

type Progress = ApiSchemas["LiveAnalysisProgress"];

function coverageLabel(bps: number | null | undefined) {
  return bps == null ? "暂无数据" : (bps / 100).toFixed(2) + "%";
}

const items = [
  ["音频覆盖", "audio_bps"],
  ["直播转写覆盖", "transcript_bps"],
  ["逐字稿校对覆盖", "correction_bps"],
  ["分段覆盖", "reading_bps"],
  ["主题时间轴引用覆盖", "timeline_bps"],
] as const;

const sources = [
  ["模型校对覆盖", "correction_model_bps"],
  ["模型分段覆盖", "reading_model_bps"],
  ["原文边界覆盖", "reading_deterministic_bps"],
  ["系统补偿覆盖", "reading_fallback_bps"],
] as const;

function AudioGaps({ progress }: { progress: Progress }) {
  const ranges = progress.audio_gaps ?? [];
  const count = progress.audio_gap_count ?? ranges.length;
  if (!count) return null;
  const label = `音频缺口 ${count} 处`;
  if (!ranges.length) return <p className="text-xs text-muted">{label}</p>;
  return (
    <details className="text-xs leading-5 text-secondary">
      <summary className="cursor-pointer rounded-sm focus-visible:outline-2 focus-visible:outline-accent">
        {label}
        {ranges.length < count && `（展示 ${ranges.length} 处）`}
      </summary>
      <ul className="flex flex-wrap gap-x-4 tabular-nums" aria-label="音频缺口区间">
        {ranges.map(({ start_ms, end_ms }) => (
          <li key={`${start_ms}-${end_ms}`}>
            {offset(start_ms, true)}–{offset(end_ms, true)}
          </li>
        ))}
      </ul>
    </details>
  );
}

export function MediaCoverage({ progress }: { progress: Progress }) {
  const emptyMs = progress.empty_asr_ms;
  return (
    <section
      aria-label="已登记媒体覆盖率"
      className="space-y-2.5 rounded-xl border border-border bg-surface-muted/35 px-3.5 py-3"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold">已登记媒体覆盖率</h3>
        <span className="text-xs text-muted">均按已登记媒体时长计算，覆盖率不代表质量</span>
      </div>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        {items.map(([label, key]) => {
          const bps = progress[key];
          return (
            <div
              key={label}
              className="min-w-0 rounded-lg border border-border/70 bg-surface/80 px-2.5 py-2 last:col-span-2 sm:last:col-span-1"
            >
              <dt className="text-xs text-muted">{label}</dt>
              <dd className="mt-0.5 text-base leading-6 font-semibold tabular-nums text-ink">
                {coverageLabel(bps)}
              </dd>
              {bps != null && (
                <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-border" aria-hidden>
                  <div
                    className="h-full rounded-full bg-accent"
                    style={{ width: `${Math.min(100, bps / 100)}%` }}
                  />
                </div>
              )}
            </div>
          );
        })}
      </dl>
      <AudioGaps progress={progress} />
      {!!emptyMs && (
        <p className="text-xs leading-5 text-muted">
          已完成识别但未返回文字的音频共 {emptyMs / 1000} 秒，不计入正文覆盖率。
        </p>
      )}
      {progress.empty_asr_ranges && !!progress.transcript_gap_count && (
        <p className="text-xs leading-5 text-warning">
          {emptyMs ? "另有" : "有"} {progress.transcript_gap_count}{" "}
          段音频尚无已核验的转写结果，请查看直播转写任务。
        </p>
      )}
      <dl aria-label="按处理来源统计" className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {sources.map(([label, key]) => (
          <div
            key={key}
            className="flex flex-wrap items-baseline justify-between gap-x-1 px-1 text-xs"
          >
            <dt className="text-muted">{label}</dt>
            <dd className="font-medium tabular-nums text-ink">{coverageLabel(progress[key])}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs leading-5 text-muted">
        模型校对包含未采纳修改的结果。分段覆盖包含模型分段、按原文唯一边界排版和关场后的系统补偿。
      </p>
    </section>
  );
}
