import { useNavigate } from "react-router-dom";
import { Pause, Play, Volume2, VolumeX, X, ArrowUpRight } from "lucide-react";
import { Button } from "../../components/ui/button";

export function PlaybackBar({
  audio,
  title,
  path,
  playing,
  toggle,
  stop,
}: {
  title: string;
  audio: { muted: boolean; toggle: () => void } | null;
  path: string;
  playing: boolean;
  toggle: () => void;
  stop: () => void;
}) {
  const navigate = useNavigate();
  return (
    <section
      aria-label="后台播放器"
      className="flex min-w-0 items-center gap-1 border-b border-border bg-surface px-2 py-1 text-xs shadow-sm"
    >
      <button
        type="button"
        className="flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-control px-2 text-left text-accent hover:bg-surface-muted"
        aria-label={"返回播放页面 " + title}
        title={title}
        onClick={() => void navigate(path)}
      >
        <ArrowUpRight aria-hidden className="size-4 shrink-0" />
        <span className="truncate">{title}</span>
      </button>
      <Button
        size="icon"
        className="size-11"
        variant="ghost"
        aria-label={playing ? "暂停后台播放" : "继续后台播放"}
        onClick={toggle}
      >
        {playing ? <Pause aria-hidden /> : <Play aria-hidden />}
      </Button>
      {audio && (
        <Button
          size="icon"
          className="size-11"
          variant="ghost"
          aria-label={audio.muted ? "取消后台静音" : "后台静音"}
          onClick={audio.toggle}
        >
          {audio.muted ? <VolumeX aria-hidden /> : <Volume2 aria-hidden />}
        </Button>
      )}
      <Button
        size="icon"
        className="size-11"
        variant="ghost"
        aria-label="结束后台播放"
        title="结束后台播放"
        onClick={stop}
      >
        <X aria-hidden />
      </Button>
    </section>
  );
}
