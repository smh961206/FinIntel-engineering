import { useState } from "react";
import { gapLabel, offset as clock } from "./playbackTime";
import { Film } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";

type Span = ApiSchemas["PlaybackSpan"];

function at(items: Span[], ms: number) {
  return items.findIndex(
    (item) => item.start_ms <= ms && (item.end_ms === null || ms < item.end_ms),
  );
}

export function Playback({
  playback,
  start,
  onReview,
}: {
  playback: ApiSchemas["LivePlayback"];
  start: number | null;
  onReview: () => void;
}) {
  const { items, session_id } = playback;
  const last = items.at(-1);
  const end = last?.end_ms ?? last?.start_ms ?? 0;
  const [seek, setSeek] = useState({
    ms: start ?? items[0]?.start_ms ?? 0,
    play: false,
    revision: 0,
  });
  const [position, setPosition] = useState(seek.ms);
  const [outside, setOutside] = useState(false);
  const [message, setMessage] = useState("");
  const [open, setOpen] = useState(start !== null);
  const index = at(items, seek.ms);
  const current = items[index];
  const next = items.find((item) => item.kind === "VIDEO" && item.start_ms > seek.ms);
  const previous = [...items]
    .reverse()
    .find((item) => item.kind === "VIDEO" && item.start_ms < (current?.start_ms ?? seek.ms));
  const [preview, setPreview] = useState<number | null>(null);
  const currentEnd = current?.end_ms;
  const right = items[index + 1];
  const left = items[index - 1];
  const gap = current?.kind === "GAP" ? current : null;
  const beforeGap =
    gap && left?.kind === "VIDEO" && left.end_ms === gap.start_ms
      ? Math.max(left.start_ms, gap.start_ms - 3000)
      : null;
  const resume = gap
    ? right?.kind === "VIDEO" && right.start_ms === gap.end_ms
      ? right
      : null
    : next;
  function jump(ms: number, play = false) {
    onReview();
    setPosition(ms);
    setOutside(false);
    setMessage("");
    setSeek((old) => ({ ms, play, revision: old.revision + 1 }));
  }
  if (!last) return <p className="p-4 text-sm text-secondary">暂无已封存录像</p>;
  return (
    <div className="border-b border-border p-3 text-sm">
      <button
        type="button"
        className="flex w-full items-center gap-2 font-semibold"
        aria-expanded={open}
        onClick={() => {
          if (open && !outside) setSeek((old) => ({ ...old, ms: position, play: false }));
          setOpen(!open);
        }}
      >
        <Film className="size-4 text-accent" aria-hidden />
        媒体回放
        <span className="ml-auto text-xs font-normal text-secondary">
          {open ? "收起" : "展开"} · {items.filter((i) => i.kind === "VIDEO").length} 片
        </span>
      </button>
      {open && (
        <div className="mt-3 space-y-2">
          {current?.kind === "VIDEO" && current.segment_id && currentEnd != null && !outside ? (
            <video
              key={seek.revision}
              aria-label="录像播放器"
              className="aspect-video w-full rounded-md bg-black"
              controls
              playsInline
              preload="metadata"
              src={`/api/v1/live-sessions/${encodeURIComponent(session_id)}/playback/${encodeURIComponent(current.segment_id)}`}
              onPlay={onReview}
              onLoadedMetadata={(event) => {
                const video = event.currentTarget;
                const offset = (seek.ms - current.start_ms) / 1000;
                if (!Number.isFinite(video.duration) || offset >= video.duration) {
                  setOutside(true);
                  return;
                }
                video.currentTime = offset;
                if (seek.play)
                  void video.play().catch(() => {
                    if (video.isConnected) setMessage("请点击播放继续。");
                  });
              }}
              onTimeUpdate={(event) =>
                setPosition(
                  Math.min(
                    currentEnd,
                    current.start_ms + Math.round(event.currentTarget.currentTime * 1000),
                  ),
                )
              }
              onError={() => setMessage("录像加载失败，请检查登录状态或文件是否可用。")}
              onEnded={() => {
                if (!right) {
                  setMessage("已到录像末尾。");
                  return;
                }
                jump(currentEnd, right.kind === "VIDEO" && right.start_ms === current.end_ms);
              }}
            />
          ) : (
            <div className="rounded-md bg-surface-muted p-3" role="status">
              <p className="font-medium">
                {outside
                  ? "此位置超出片内可播放范围"
                  : current?.kind === "GAP"
                    ? `此处${gapLabel(current)}，已停止回放`
                    : current
                      ? "此段录像不可用"
                      : "此处没有已登记录像"}
              </p>
              {outside && current && (
                <Button size="compact" onClick={() => jump(current.start_ms)}>
                  返回本片开头
                </Button>
              )}
              {current && !outside && (
                <p className="mt-1 tabular-nums">
                  {clock(current.start_ms, true)} –{" "}
                  {current.end_ms === null ? "尚未恢复" : clock(current.end_ms, true)}
                </p>
              )}
              {gap && gap.end_ms !== null && (
                <p className="mt-1 text-secondary">
                  {gap.gap_precision === "WALL_CLOCK_ESTIMATE" ? "按本机时钟估算，缺失约" : "缺失"}{" "}
                  {(gap.end_ms - gap.start_ms) / 1000} 秒{!resume && " · 恢复点暂无可播放录像"}
                </p>
              )}
              <div className="mt-2 flex flex-wrap gap-2">
                {beforeGap !== null && (
                  <Button size="compact" onClick={() => jump(beforeGap, true)}>
                    {gap?.gap_cause === "DISCONNECT" ? "回看断流前" : "回看缺口前"}
                  </Button>
                )}
                {resume && (
                  <Button size="compact" onClick={() => jump(resume.start_ms, true)}>
                    从 {clock(resume.start_ms, true)} 继续播放
                  </Button>
                )}
              </div>
            </div>
          )}
          {message && <p role="status">{message}</p>}
          <div className="flex justify-between text-xs tabular-nums text-secondary">
            <span>会话位置 {clock(preview ?? position)}</span>
            <span>{clock(end)}</span>
          </div>
          <input
            className="w-full cursor-pointer accent-accent"
            aria-label="会话回放位置"
            type="range"
            min={0}
            max={Math.max(0, end - (last.end_ms === null ? 0 : 1))}
            step={1}
            value={Math.min(end, preview ?? position)}
            aria-valuetext={clock(preview ?? position)}
            onPointerDown={() => setPreview(position)}
            onPointerCancel={() => setPreview(null)}
            onPointerUp={(event) => {
              setPreview(null);
              jump(event.currentTarget.valueAsNumber);
            }}
            onChange={(event) =>
              preview === null
                ? jump(event.currentTarget.valueAsNumber)
                : setPreview(event.currentTarget.valueAsNumber)
            }
          />
          <div className="flex flex-wrap justify-between gap-1">
            <Button
              size="compact"
              disabled={!previous}
              onClick={() => previous && jump(previous.start_ms)}
            >
              上一片
            </Button>
            <Button size="compact" disabled={!next} onClick={() => next && jump(next.start_ms)}>
              下一片
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
