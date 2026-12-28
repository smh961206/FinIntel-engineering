import { AudioLines, Ellipsis, PictureInPicture2, RectangleHorizontal } from "lucide-react";
import { useState } from "react";
import { Popover, PopoverContent, PopoverTrigger } from "../../components/ui/popover";
import { GapMode } from "./GapMode";

type Option = {
  label: string;
  text?: string;
  icon: typeof AudioLines;
  pressed?: boolean;
  title?: string;
  run: () => void;
};

export function PlaybackOptions({
  compact,
  theater,
  toggleTheater,
  picture,
  background,
  toggleBackground,
  gapMode,
}: {
  compact: boolean;
  theater: boolean;
  toggleTheater: (() => void) | null;
  picture: (() => void) | null;
  background: boolean;
  toggleBackground: (() => void) | null;
  gapMode: { automatic: boolean; change: (next: boolean) => void } | null;
}) {
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const actions: Option[] = [];
  if (toggleTheater)
    actions.push({
      label: theater ? "退出剧场模式" : "剧场模式",
      icon: RectangleHorizontal,
      pressed: theater,
      title: theater ? "退出剧场模式（Esc）" : "剧场模式",
      run: toggleTheater,
    });
  if (picture) actions.push({ label: "画中画", icon: PictureInPicture2, run: picture });
  if (toggleBackground)
    actions.push({
      label: "允许后台播放",
      text: background ? "后台已开" : "后台播放",
      icon: AudioLines,
      pressed: background,
      title: background ? "关闭后台播放，切走时暂停" : "切换应用标签后继续播放",
      run: toggleBackground,
    });
  if (!actions.length && !gapMode) return null;

  return (
    <div ref={setContainer}>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          aria-label="更多播放选项"
          title="更多播放选项"
          className="grid size-9 place-items-center rounded-full hover:bg-white/15 data-[state=open]:bg-white/20 pointer-coarse:size-11"
        >
          <Ellipsis aria-hidden className="size-5" />
        </PopoverTrigger>
        <PopoverContent
          container={compact ? null : container}
          align="end"
          aria-label="播放选项"
          sideOffset={4}
          className="w-60 space-y-1 p-1"
        >
          {actions.length > 0 && (
            <div className="flex gap-1">
              {actions.map(({ label, text, icon: Icon, pressed, title, run }) => (
                <button
                  key={label}
                  type="button"
                  title={title}
                  aria-label={label}
                  aria-pressed={pressed}
                  className="flex min-h-11 flex-1 flex-col items-center justify-center gap-1 rounded-lg text-xs hover:bg-surface-muted aria-pressed:bg-accent-soft aria-pressed:text-accent"
                  onClick={() => {
                    setOpen(false);
                    run();
                  }}
                >
                  <Icon aria-hidden className="size-4" />
                  {text ?? label}
                </button>
              ))}
            </div>
          )}
          {gapMode && <GapMode {...gapMode} />}
        </PopoverContent>
      </Popover>
    </div>
  );
}
