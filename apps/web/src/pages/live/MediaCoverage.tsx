import type { ApiSchemas } from "../../api/client";

type Progress = ApiSchemas["LiveAnalysisProgress"];

function coverageLabel(bps: number | null) {
  return bps === null ? "暂无数据" : (bps / 100).toFixed(2) + "%";
}

const items = [
  ["音频覆盖", "audio_bps"],
  ["转写覆盖", "transcript_bps"],
  ["校对覆盖", "correction_bps"],
  ["时间轴引用覆盖", "timeline_bps"],
] as const;

export function MediaCoverage({ progress }: { progress: Progress }) {
  return (
    <section aria-label="已登记媒体覆盖率" className="space-y-2">
      <h3 className="text-sm font-semibold">已登记媒体覆盖率</h3>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {items.map(([label, key]) => (
          <div key={label} className="rounded-md bg-surface-muted px-2 py-1.5">
            <dt className="text-xs text-muted">{label}</dt>
            <dd className="mt-0.5 text-sm tabular-nums text-ink">{coverageLabel(progress[key])}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
