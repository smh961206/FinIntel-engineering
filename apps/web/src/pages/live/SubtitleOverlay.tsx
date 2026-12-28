import { cn } from "../../lib/utils";

export function SubtitleOverlay({
  text,
  hidden,
  controlsHeight,
}: {
  text: string;
  hidden: boolean;
  controlsHeight: number;
}) {
  return (
    <div
      style={!hidden && controlsHeight ? { bottom: controlsHeight + 6 } : undefined}
      className={cn(
        "player-subtitle pointer-events-none absolute inset-x-2 @md:inset-x-4 flex justify-center",
        hidden
          ? "bottom-4 @min-[32rem]:bottom-5"
          : "bottom-24 pointer-coarse:bottom-[6.25rem] @min-[32rem]:bottom-[4.5rem] @min-[32rem]:pointer-coarse:bottom-[5.25rem]",
      )}
    >
      <p
        role="note"
        aria-label="视频字幕"
        lang="zh-CN"
        className="min-w-0 max-w-[42em] rounded-md bg-black/65 px-2.5 py-1 text-center text-sm leading-5 font-medium text-white text-shadow-sm text-shadow-black backdrop-blur-[2px] @md:text-base @md:leading-6"
      >
        <span className="line-clamp-2 break-all text-balance">{text}</span>
      </p>
    </div>
  );
}
