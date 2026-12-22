import { Link } from "react-router-dom";
import type { ApiSchemas } from "../../api/client";
import { DialogClose } from "../../components/ui/dialog";
import { offset } from "./playbackTime";

type Progress = ApiSchemas["LiveAnalysisProgress"];
type Gap = ApiSchemas["LiveCoverageGap"];

function coverageLabel(bps: number | null) {
  return bps === null ? "暂无数据" : (bps / 100).toFixed(2) + "%";
}

const items = [
  ["音频覆盖", "audio_bps", "audio_gaps", "audio_gap_count"],
  ["直播转写覆盖", "transcript_bps", "transcript_gaps", "transcript_gap_count"],
  ["逐字稿校对覆盖", "correction_bps", "correction_gaps", "correction_gap_count"],
  ["主题时间轴引用覆盖", "timeline_bps", "timeline_gaps", "timeline_gap_count"],
] as const;

function GapList({
  sessionId,
  gaps,
  count,
}: {
  sessionId: string;
  gaps: Gap[] | undefined;
  count: number | undefined;
}) {
  const rows = gaps ?? [];
  const total = count ?? rows.length;
  if (!total) return null;
  return (
    <ul className="mt-1 space-y-0.5">
      {rows.map((gap) => (
        <li key={`${gap.start_ms}-${gap.end_ms}`}>
          <DialogClose asChild>
            <Link
              className="text-xs text-accent hover:underline"
              to={"/live/" + sessionId}
              state={{ taskSession: sessionId, taskStart: gap.start_ms }}
            >
              缺失 {offset(gap.start_ms)}–{offset(gap.end_ms)}
            </Link>
          </DialogClose>
        </li>
      ))}
      {total > rows.length && (
        <li className="text-xs text-secondary">还有 {total - rows.length} 段未列出</li>
      )}
    </ul>
  );
}

export function MediaCoverage({ progress, sessionId }: { progress: Progress; sessionId: string }) {
  return (
    <section aria-label="已登记媒体覆盖率" className="space-y-2">
      <h3 className="text-sm font-semibold">已登记媒体覆盖率</h3>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {items.map(([label, key, gaps, count]) => (
          <div key={label} className="rounded-md bg-surface-muted px-2 py-1.5">
            <dt className="text-xs text-muted">{label}</dt>
            <dd className="mt-0.5 text-sm tabular-nums text-ink">{coverageLabel(progress[key])}</dd>
            <GapList sessionId={sessionId} gaps={progress[gaps]} count={progress[count]} />
          </div>
        ))}
      </dl>
    </section>
  );
}
