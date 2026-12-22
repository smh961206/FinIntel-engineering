import { useState } from "react";
import { ChevronDown } from "lucide-react";
import { Link } from "react-router-dom";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { DialogClose } from "../../components/ui/dialog";
import { cn } from "../../lib/utils";
import { offset } from "./playbackTime";

type Progress = ApiSchemas["LiveAnalysisProgress"];
type Gap = ApiSchemas["LiveCoverageGap"];

const PREVIEW_GAPS = 2;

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
  const [expanded, setExpanded] = useState(false);
  const rows = gaps ?? [];
  const total = count ?? rows.length;
  if (!total) return null;
  const visible = expanded ? rows : rows.slice(0, PREVIEW_GAPS);
  const hiddenListed = Math.max(0, rows.length - visible.length);
  const unlisted = Math.max(0, total - rows.length);
  return (
    <div className="mt-2 space-y-1">
      <ul className="space-y-0.5">
        {visible.map((gap) => (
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
      </ul>
      {(hiddenListed > 0 || (expanded && rows.length > PREVIEW_GAPS)) && (
        <Button
          type="button"
          size="compact"
          variant="ghost"
          className="h-7 gap-1 px-1.5 text-xs text-accent"
          aria-expanded={expanded}
          onClick={() => setExpanded((open) => !open)}
        >
          {expanded ? "收起缺失区间" : `展开其余 ${hiddenListed} 段`}
          <ChevronDown
            aria-hidden
            className={cn("size-3.5 transition-transform", expanded && "rotate-180")}
          />
        </Button>
      )}
      {unlisted > 0 && <p className="text-xs text-secondary">还有 {unlisted} 段未列出</p>}
    </div>
  );
}

export function MediaCoverage({ progress, sessionId }: { progress: Progress; sessionId: string }) {
  return (
    <section aria-label="已登记媒体覆盖率" className="space-y-2">
      <h3 className="text-sm font-semibold">已登记媒体覆盖率</h3>
      <dl className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-4">
        {items.map(([label, key, gaps, count]) => {
          const bps = progress[key];
          return (
            <div
              key={label}
              className="flex min-h-[7.5rem] flex-col rounded-lg border border-border bg-surface-muted/70 px-3 py-2.5"
            >
              <dt className="text-xs text-muted">{label}</dt>
              <dd className="mt-0.5 text-lg font-semibold tabular-nums text-ink">
                {coverageLabel(bps)}
              </dd>
              {bps !== null && (
                <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-border" aria-hidden>
                  <div
                    className="h-full rounded-full bg-accent"
                    style={{ width: `${Math.min(100, bps / 100)}%` }}
                  />
                </div>
              )}
              <GapList sessionId={sessionId} gaps={progress[gaps]} count={progress[count]} />
            </div>
          );
        })}
      </dl>
    </section>
  );
}
