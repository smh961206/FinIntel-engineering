import { Button } from "../../components/ui/button";
import { SegmentedControl } from "../../components/ui/segmented-control";
import { gapDuration, offset } from "./playbackTime";

export interface GapTransition {
  start: number;
  end: number;
  segment: string;
  phase: "checking" | "played" | "failed";
}

export function GapMode({
  automatic,
  change,
  transition,
  review,
  origin,
}: {
  automatic: boolean;
  change: (auto: boolean) => void;
  transition: GapTransition | null;
  review: () => void;
  origin: number;
}) {
  return (
    <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-3 px-2 py-1">
      <SegmentedControl<boolean>
        label="回放缺口处理"
        value={automatic}
        options={[
          [true, "连续观看"],
          [false, "核对原始时间"],
        ]}
        className="pointer-coarse:[&_button]:min-h-11"
        onChange={change}
      />
      {transition && (
        <div className="flex min-w-0 items-center gap-2 text-xs text-muted">
          <span role="status">
            {transition.phase === "checking"
              ? "正在核对后续录像…"
              : transition.phase === "failed"
                ? "后续录像未能播放，已停在缺口。"
                : "已略过 " +
                  gapDuration({
                    kind: "GAP",
                    segment_id: null,
                    start_ms: transition.start,
                    end_ms: transition.end,
                  })}
          </span>
          {transition.phase === "played" && (
            <Button
              variant="ghost"
              size="compact"
              title={"回到 " + offset(transition.start - origin, true) + " 查看原始缺口"}
              className="text-accent pointer-coarse:min-h-11"
              onClick={review}
            >
              回看缺口
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
