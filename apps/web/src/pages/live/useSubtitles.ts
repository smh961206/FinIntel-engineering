import { useState } from "react";
import { recall, remember } from "./preferences";
import type { SubtitleCue } from "./subtitleTracks";

const tracks = [
  ["corrected", "校对稿"],
  ["raw", "原稿"],
  ["both", "双行对照"],
  ["off", "关闭字幕"],
] as const;
const positions = [
  ["bottom", "下方"],
  ["top", "上方"],
] as const;
const sizes = [
  ["small", "小"],
  ["medium", "中"],
  ["large", "大"],
] as const;

function useOption<T extends string>(
  key: string,
  options: readonly (readonly [T, string])[],
  fallback: T,
) {
  const [value, setValue] = useState<T>(() => options[recall(key, -1)]?.[0] ?? fallback);
  function change(next: T) {
    setValue(next);
    remember(
      key,
      options.findIndex(([id]) => id === next),
    );
  }
  return { value, onChange: change, options };
}

export function useSubtitles(cue: SubtitleCue | undefined) {
  const track = useOption("subtitle.track", tracks, "corrected");
  const position = useOption("subtitle.position", positions, "bottom");
  const size = useOption("subtitle.size", sizes, "medium");
  const [open, setOpen] = useState(false);
  const first =
    track.value === "off"
      ? undefined
      : track.value === "raw"
        ? cue?.raw
        : track.value === "both"
          ? (cue?.raw ?? cue?.corrected)
          : (cue?.corrected ?? cue?.raw);
  const second = track.value === "both" && cue?.raw ? cue.corrected : undefined;
  return {
    track,
    position,
    size,
    open,
    setOpen,
    first,
    second,
    missingRaw: !!cue?.corrected && !cue.raw,
  };
}

export type Subtitles = ReturnType<typeof useSubtitles>;
