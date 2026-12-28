import {
  useLayoutEffect,
  useEffect,
  useEffectEvent,
  useRef,
  type VideoHTMLAttributes,
} from "react";
import flvjs from "flv.js";
import { LIVE_SYNC_SECONDS } from "./playbackTime";

type Props = VideoHTMLAttributes<HTMLVideoElement> & {
  active: boolean;
  archiveHls?: boolean;
  onAspect?: (portrait: boolean) => void;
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
  archiveHls = false,
  onAspect,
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
  // 预载片切为主片、HLS 中途切换画幅时都按当前解码尺寸更新。
  useLayoutEffect(() => {
    const video = ref.current;
    if (!video || !active || !onAspect) return;
    const measure = () => {
      if (video.videoWidth && video.videoHeight) onAspect(video.videoHeight > video.videoWidth);
    };
    measure();
    video.addEventListener("loadedmetadata", measure);
    video.addEventListener("resize", measure);
    return () => {
      video.removeEventListener("loadedmetadata", measure);
      video.removeEventListener("resize", measure);
    };
  }, [active, onAspect]);
  // 起播点只在创建播放源时读取。同源 seek 已直接设置 currentTime。
  const initialPosition = useEffectEvent(() => startSeconds);
  const failRequest = useEffectEvent(onFailure);
  // HLS 明确拒绝或过期后，浏览器还可能上报同一次加载的原生 error。
  const terminal = useRef(false);
  useLayoutEffect(() => {
    const video = ref.current;
    return () => {
      if (video && !video.paused) video.pause();
    };
  }, []);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const video = element;
    terminal.current = false;
    if (!stream && !archiveHls) {
      const player = flvjs.createPlayer({ type: "mp4", url });
      player.attachMediaElement(video);
      player.load();
      return () => player.destroy();
    }
    let disposed = false;
    let detach = () => video.removeAttribute("src");
    const fail = (status?: number) => {
      if (disposed || !video.isConnected || terminal.current) return;
      if (status === 401 || status === 403 || (archiveHls && status === 410)) {
        terminal.current = true;
        if (status === 401) report("登录已失效，请重新登录后播放。");
        else if (status === 403) report("当前无权播放，请检查登录状态。");
        else report("录像已过期，无法播放。");
        return;
      }
      failRequest(video);
    };
    if (typeof MediaSource === "undefined" && video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = url;
    } else {
      void import("hls.js")
        .then(({ default: Hls }) => {
          if (disposed) return;
          if (!Hls.isSupported()) {
            if (video.canPlayType("application/vnd.apple.mpegurl")) video.src = url;
            else if (archiveHls) failRequest(video);
            else report("浏览器不支持 HLS 播放，请使用支持媒体扩展的浏览器。");
            return;
          }
          const engine = new Hls(
            archiveHls
              ? { startPosition: initialPosition() }
              : {
                  startPosition: follow ? -1 : initialPosition(),
                  liveSyncDuration: LIVE_SYNC_SECONDS,
                  backBufferLength: 30,
                  maxBufferLength: 36,
                  // 只有跟随直播时才自动追赶；手动回看保留用户选择的位置。
                  liveMaxLatencyDuration: follow ? 2 * LIVE_SYNC_SECONDS : Infinity,
                  maxLiveSyncPlaybackRate: follow ? 1.1 : 1,
                },
          );
          detach = () => engine.destroy();
          engine.on(Hls.Events.ERROR, (_, data) => {
            if (data.fatal) fail(data.response?.code);
          });
          engine.loadSource(url);
          engine.attachMedia(video);
        })
        .catch(() => fail());
    }
    return () => {
      disposed = true;
      detach();
    };
  }, [url, stream, archiveHls, follow, report]);
  // 预载片段升为当前片时，元数据可能早已就绪。
  const activate = useEffectEvent(prepare);
  useEffect(() => {
    const video = ref.current;
    if (!video || !active || terminal.current) return;
    if (video.error) failRequest(video);
    else if (video.readyState >= 1) activate(video);
  }, [active, report]);
  return (
    <video
      {...props}
      ref={ref}
      onLoadedMetadata={(event) => {
        if (active && !terminal.current) prepare(event.currentTarget);
      }}
      onError={(event) => {
        if (active && !terminal.current) onFailure(event.currentTarget);
      }}
    />
  );
}
