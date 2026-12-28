import { Settings } from "lucide-react";
import { useState } from "react";
import { Popover, PopoverContent, PopoverTrigger } from "../../components/ui/popover";
import { SegmentedControl } from "../../components/ui/segmented-control";

export interface GapTransition {
  start: number;
  end: number;
  segment: string;
  phase: "checking" | "played" | "failed";
}

export function GapMode({
  compact,
  automatic,
  change,
}: {
  compact?: boolean;
  automatic: boolean;
  change: (auto: boolean) => void;
}) {
  // 全屏时浏览器只显示播放器的后代，浮层也要挂在画面内。
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  return (
    <div ref={setContainer} className="shrink-0">
      <Popover>
        <PopoverTrigger
          aria-label="回放设置"
          title={automatic ? "回放设置 · 连续观看" : "回放设置 · 核对原始时间"}
          className="grid size-8 place-items-center rounded-control bg-black/70 text-white hover:bg-black/90 data-[state=open]:bg-white/20 pointer-coarse:h-11"
        >
          <Settings aria-hidden className="size-4" />
        </PopoverTrigger>
        <PopoverContent
          container={compact ? null : container}
          align="end"
          aria-label="回放设置"
          className="p-2"
        >
          <p className="mb-1.5 text-sm font-medium">遇到断流时</p>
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
          <p className="mt-1.5 text-xs text-muted">
            {automatic ? "确认后续录像可播后自动跳过缺口" : "停在缺口起点，手动继续播放"}
          </p>
        </PopoverContent>
      </Popover>
    </div>
  );
}
