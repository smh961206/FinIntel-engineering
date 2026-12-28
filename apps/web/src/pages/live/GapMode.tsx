import { SegmentedControl } from "../../components/ui/segmented-control";

export interface GapTransition {
  start: number;
  end: number;
  segment: string;
  phase: "checking" | "played" | "failed";
}

export function GapMode({
  automatic,
  change,
}: {
  automatic: boolean;
  change: (auto: boolean) => void;
}) {
  return (
    <div
      className="flex items-center gap-1"
      title={automatic ? "确认后续录像可播后自动跳过缺口" : "停在缺口起点，手动继续播放"}
    >
      <p className="shrink-0 pl-1 text-xs text-muted">断流时</p>
      <SegmentedControl<boolean>
        label="回放缺口处理"
        value={automatic}
        options={[
          [true, "连续观看"],
          [false, "核对原始时间"],
        ]}
        className="flex-1 flex-nowrap p-0.5 [&_button]:flex-1 [&_button]:whitespace-nowrap [&_button]:px-1 pointer-coarse:[&_button]:min-h-11"
        onChange={change}
      />
    </div>
  );
}
