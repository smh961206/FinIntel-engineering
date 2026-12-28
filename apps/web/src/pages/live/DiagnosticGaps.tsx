import { useState } from "react";
import { Film } from "lucide-react";

import { Button } from "../../components/ui/button";
import { PanelHeading } from "../../components/PanelHeader";
import { confirmedGap, isDiscontinuity, type GapPlayer } from "./confirmedGap";
import { offset, playbackView } from "./playbackTime";
import type { PlaybackEvidence } from "./recordingProcessData";

export function DiagnosticGaps({
  sessionId,
  playback,
  onSeek,
  known,
}: {
  sessionId: string;
  playback: PlaybackEvidence;
  onSeek: GapPlayer;
  known: boolean;
}) {
  const [limit, setLimit] = useState(5);
  const [message, setMessage] = useState("");
  const index = playback.index;
  const valid = index && index.session_id === sessionId && !playback.failed && !playback.stale;
  const spans = valid
    ? [...index.items, ...(index.media_gaps ?? [])]
        .filter(isDiscontinuity)
        .sort((a, b) => a.start_ms - b.start_ms)
    : [];
  if (!known && !spans.length) return null;
  const origin = valid ? playbackView(index).origin_ms : 0;
  return (
    <section className="surface-panel space-y-2 p-3 sm:p-4">
      <PanelHeading as="h3" icon={Film}>
        缺口回放
      </PanelHeading>
      {!spans.length && (
        <p className="text-xs text-secondary">尚无可核对的本场缺口位置，请等待回放索引更新。</p>
      )}
      {spans.slice(0, limit).map((span, i) => {
        const { start_ms: start, end_ms: end } = span;
        if (end === null) return null;
        const label = offset(start - origin, true) + " – " + offset(end - origin, true);
        const gap = valid && confirmedGap(index, start);
        return (
          <div
            key={String(start) + "-" + String(i)}
            className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2"
          >
            <span className="text-sm tabular-nums">{label}</span>
            {gap && gap.end === end && playback.seek ? (
              <div className="flex flex-wrap gap-1">
                {(["before", "after"] as const).map((side) => {
                  const text = side === "before" ? "看缺口前" : "看恢复后";
                  return (
                    <Button
                      key={side}
                      aria-label={text + " " + label}
                      onClick={() => {
                        if (!onSeek({ sessionId, start, end, side }))
                          setMessage("回放索引已变化或播放器尚未就绪，请重新核对。");
                      }}
                    >
                      {text}
                    </Button>
                  );
                })}
              </div>
            ) : (
              <span className="text-xs text-secondary">两侧录像或索引待核验</span>
            )}
          </div>
        );
      })}
      {spans.length > limit && <Button onClick={() => setLimit(limit + 5)}>查看更多缺口</Button>}
      {message && (
        <p role="status" className="text-xs text-warning">
          {message}
        </p>
      )}
    </section>
  );
}
