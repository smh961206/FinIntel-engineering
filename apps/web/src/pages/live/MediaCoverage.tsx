import type { ApiSchemas } from "../../api/client";

type Progress = ApiSchemas["LiveAnalysisProgress"];

function coverageLabel(bps: number | null) {
  return bps === null ? "暂无数据" : (bps / 100).toFixed(2) + "%";
}

const items = [
  ["音频覆盖", "audio_bps"],
  ["直播转写覆盖", "transcript_bps"],
  ["逐字稿校对覆盖", "correction_bps"],
  ["主题时间轴引用覆盖", "timeline_bps"],
] as const;

export function MediaCoverage({ progress }: { progress: Progress }) {
  return (
    <section
      aria-label="已登记媒体覆盖率"
      className="space-y-2.5 rounded-xl border border-border bg-surface-muted/35 px-3.5 py-3"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold">已登记媒体覆盖率</h3>
        <span className="text-[11px] text-muted">按已登记媒体时长计算</span>
      </div>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {items.map(([label, key]) => {
          const bps = progress[key];
          return (
            <div
              key={label}
              className="min-w-0 rounded-lg border border-border/70 bg-surface/80 px-2.5 py-2"
            >
              <dt className="truncate text-[11px] text-muted" title={label}>
                {label}
              </dt>
              <dd className="mt-0.5 text-base leading-6 font-semibold tabular-nums text-ink">
                {coverageLabel(bps)}
              </dd>
              {bps !== null && (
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
    </section>
  );
}
