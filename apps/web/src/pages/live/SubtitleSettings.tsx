import { Captions, CaptionsOff } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger } from "../../components/ui/popover";
import { SegmentedControl } from "../../components/ui/segmented-control";
import { cn } from "../../lib/utils";
import type { Subtitles } from "./useSubtitles";

export function SubtitleSettings({
  state,
  container,
  className,
}: {
  state: Subtitles;
  container: Element | null;
  className: string;
}) {
  const { track, position, size, open, setOpen, missingRaw } = state;
  const Icon = track.value === "off" ? CaptionsOff : Captions;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger type="button" aria-label="字幕设置" title="字幕设置" className={className}>
        <Icon aria-hidden />
      </PopoverTrigger>
      <PopoverContent
        container={container}
        side="top"
        align="end"
        aria-label="字幕设置"
        className="w-72 space-y-3 text-sm pointer-coarse:[&_button]:min-h-11"
      >
        <h3 className="font-semibold">字幕设置</h3>
        <SegmentedControl label="字幕版本" className="grid w-full grid-cols-2" {...track} />
        <p className="text-xs leading-5 text-secondary">
          {missingRaw && (track.value === "raw" || track.value === "both")
            ? track.value === "raw"
              ? "此处没有可用的原稿，暂不显示字幕。"
              : "此处没有可用的原稿，只显示校对稿。"
            : track.value === "both"
              ? "上行是原稿，下行是校对稿。未校对时只显示原稿。"
              : track.value === "corrected"
                ? "未校对时先显示原稿，校对完成后从下一句切换。"
                : "字幕设置不影响逐字稿。"}
        </p>
        <div className="flex items-center justify-between">
          <span>位置</span>
          <SegmentedControl label="字幕位置" {...position} />
        </div>
        <div className="flex items-center justify-between">
          <span>字号</span>
          <SegmentedControl label="字幕字号" {...size} />
        </div>
      </PopoverContent>
    </Popover>
  );
}

export function SubtitleOverlay({
  state,
  hidden,
  controlsHeight,
}: {
  state: Subtitles;
  hidden: boolean;
  controlsHeight: number;
}) {
  const { first, second, position, size } = state;
  if (!first) return null;
  return (
    <div
      style={
        position.value === "bottom" && !hidden && controlsHeight
          ? { bottom: controlsHeight + 4 }
          : undefined
      }
      className={cn(
        "pointer-events-none absolute inset-x-3 flex justify-center",
        position.value === "top"
          ? hidden
            ? "top-4"
            : "top-14"
          : hidden
            ? "bottom-4 @min-[32rem]:bottom-5"
            : "bottom-24 pointer-coarse:bottom-[6.25rem] @min-[32rem]:bottom-[4.5rem] @min-[32rem]:pointer-coarse:bottom-[5.25rem]",
      )}
    >
      <p
        role="note"
        aria-label="视频字幕"
        lang="zh-CN"
        className={cn(
          "min-w-0 max-w-full rounded-md bg-black/80 px-3 py-1 text-center font-medium text-white shadow-[0_2px_10px_rgba(0,0,0,0.45)]",
          size.value === "small"
            ? "text-xs leading-4 @md:text-sm @md:leading-5"
            : size.value === "medium"
              ? "text-sm leading-5 @md:text-base @md:leading-6"
              : "text-base leading-5 @md:text-xl @md:leading-7",
        )}
      >
        {second ? (
          <>
            <span className="block truncate opacity-85">{first}</span>
            <span className="block truncate">{second}</span>
          </>
        ) : (
          <span className="line-clamp-2 break-all text-balance">{first}</span>
        )}
      </p>
    </div>
  );
}
