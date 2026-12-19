import { useEffect, useEffectEvent, useRef, type VideoHTMLAttributes } from "react";
import flvjs from "flv.js";

type Props = VideoHTMLAttributes<HTMLVideoElement> & {
  active: boolean;
  prepare: (video: HTMLVideoElement) => void;
  url: string;
  stream: boolean;
  follow: boolean;
  startSeconds: number;
  report: (message: string) => void;
  onFailure: (video: HTMLVideoElement) => void;
};

export function MediaVideo({
  active,
  prepare,
  url,
  stream,
  follow,
  startSeconds,
  report,
  onFailure,
  ...props
}: Props) {
  const ref = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const video = element;
    if (!stream) {
      const player = flvjs.createPlayer({ type: "mp4", url });
      player.attachMediaElement(video);
      player.load();
      return () => player.destroy();
    }
    let disposed = false;
    let detach = () => video.removeAttribute("src");
    const fail = () => {
      if (!disposed) report("直播源暂不可用，请重试或选择已封存的录像。");
    };
    if (typeof MediaSource === "undefined" && video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = url;
    } else {
      void import("hls.js")
        .then(({ default: Hls }) => {
          if (disposed) return;
          if (!Hls.isSupported()) {
            if (video.canPlayType("application/vnd.apple.mpegurl")) video.src = url;
            else report("浏览器不支持 HLS 播放，请使用支持媒体扩展的浏览器。");
            return;
          }
          const engine = new Hls({
            startPosition: follow ? -1 : startSeconds,
            liveSyncDuration: 36,
            backBufferLength: 30,
            maxBufferLength: 36,
            // 回看时不能自动跳回最新片段。
            liveMaxLatencyDuration: Infinity,
          });
          detach = () => engine.destroy();
          engine.on(Hls.Events.ERROR, (_, data) => {
            if (data.fatal) fail();
          });
          engine.loadSource(url);
          engine.attachMedia(video);
        })
        .catch(fail);
    }
    return () => {
      disposed = true;
      detach();
    };
  }, [url, stream, follow, startSeconds, report]);
  // 预载片段升为当前片时，元数据可能早已就绪。
  const activate = useEffectEvent(prepare);
  const failActive = useEffectEvent(onFailure);
  useEffect(() => {
    const video = ref.current;
    if (!video || !active) return;
    if (video.error) failActive(video);
    else if (video.readyState >= 1) activate(video);
  }, [active, report]);
  return (
    <video
      {...props}
      ref={ref}
      onLoadedMetadata={(event) => {
        if (active) prepare(event.currentTarget);
      }}
      onError={(event) => {
        if (active) onFailure(event.currentTarget);
      }}
    />
  );
}
