import { AudioLines, Ellipsis, PictureInPicture2, RectangleHorizontal } from "lucide-react";
import { useLayoutEffect, useState } from "react";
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

const menuOffset = 4;

export function PlaybackOptions({
  compact,
  captionVisible,
  theater,
  toggleTheater,
  picture,
  background,
  toggleBackground,
  gapMode,
}: {
  compact: boolean;
  captionVisible: boolean;
  theater: boolean;
  toggleTheater: (() => void) | null;
  picture: (() => void) | null;
  background: boolean;
  toggleBackground: (() => void) | null;
  gapMode: { automatic: boolean; change: (next: boolean) => void } | null;
}) {
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const [panel, setPanel] = useState<HTMLDivElement | null>(null);
  const [beside, setBeside] = useState(false);
  // 只在菜单展开时测量。用按钮下沿预测下拉位置，避免移到左侧后反复切换。
  useLayoutEffect(() => {
    if (!open || compact || !captionVisible || !container || !panel) return;
    const frame = container.closest(".player-frame");
    const subtitle = frame?.querySelector(".player-subtitle");
    if (!frame || !subtitle) return;
    const measure = () => {
      const below = container.getBoundingClientRect().bottom + menuOffset + panel.offsetHeight;
      setBeside(below + 4 > subtitle.getBoundingClientRect().top);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    for (const el of [frame, container, panel, subtitle]) observer.observe(el);
    return () => observer.disconnect();
  }, [open, compact, captionVisible, container, panel]);
  const placeLeft = !compact && captionVisible && beside;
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
          ref={setPanel}
          container={compact ? null : container}
          side={placeLeft ? "left" : "bottom"}
          align={placeLeft ? "start" : "end"}
          aria-label="播放选项"
          sideOffset={menuOffset}
          className={
            placeLeft ? "w-[min(15rem,100cqw_-_4rem)] space-y-1 p-1" : "w-60 space-y-1 p-1"
          }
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
