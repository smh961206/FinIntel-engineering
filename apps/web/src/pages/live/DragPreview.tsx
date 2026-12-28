import { useEffect, useRef, type RefObject } from "react";
import type Hls from "hls.js";

// 只为停留中的拖动解码一帧。预览不加入工作区的 video 列表，也不接管音频或画中画。
export function DragPreview({
  url,
  seconds,
  stream,
  nextRequest,
}: {
  url: string;
  seconds: number;
  stream: boolean;
  nextRequest: RefObject<number>;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const surface = canvas.current;
    if (!surface) return;
    let video: HTMLVideoElement | undefined;
    let engine: Hls | undefined;
    let disposed = false;
    let timeout: number | undefined;
    function release() {
      disposed = true;
      window.clearTimeout(timeout);
      if (!video) return;
      video.onerror = video.onloadedmetadata = video.onseeked = null;
      engine?.destroy();
      video.removeAttribute("src");
      video.load();
      video = undefined;
    }
    function draw() {
      if (!video || !surface || disposed || video.seeking || video.readyState < 2) return;
      if (Math.abs(video.currentTime - seconds) > 0.15 || !video.videoWidth || !video.videoHeight)
        return;
      const context = surface.getContext("2d");
      if (!context) return release();
      const scale = Math.min(surface.width / video.videoWidth, surface.height / video.videoHeight);
      const w = video.videoWidth * scale;
      const h = video.videoHeight * scale;
      try {
        context.drawImage(video, (surface.width - w) / 2, (surface.height - h) / 2, w, h);
        surface.hidden = false;
      } catch {
        // 解码资源被回收时只保留定位文字。
        surface.hidden = true;
      } finally {
        release();
      }
    }
    async function load() {
      if (document.hidden || !surface?.isConnected) return;
      nextRequest.current = performance.now() + 1500;
      timeout = window.setTimeout(release, 4500);
      video = document.createElement("video");
      video.muted = true;
      video.playsInline = true;
      video.preload = "auto";
      video.onerror = release;
      video.onseeked = draw;
      video.onloadedmetadata = () => {
        if (!video || seconds >= video.duration) return release();
        video.currentTime = seconds;
      };
      // 与主播放器保持相同的时间轴。部分浏览器宣称支持原生 HLS，却会将早期位置钳制在直播边缘。
      if (
        !stream ||
        (typeof MediaSource === "undefined" && video.canPlayType("application/vnd.apple.mpegurl"))
      ) {
        video.src = url;
        return;
      }
      const { default: Hls } = await import("hls.js");
      if (disposed) return;
      if (!Hls.isSupported()) {
        if (video.canPlayType("application/vnd.apple.mpegurl")) video.src = url;
        else release();
        return;
      }
      engine = new Hls({
        startPosition: seconds,
        maxBufferLength: 1,
        maxMaxBufferLength: 2,
        maxBufferSize: 1,
        backBufferLength: 0,
        lowLatencyMode: false,
      });
      engine.on(Hls.Events.ERROR, (_, data) => {
        if (data.fatal) release();
      });
      engine.loadSource(url);
      engine.attachMedia(video);
    }
    const timer = window.setTimeout(
      () => void load().catch(release),
      Math.max(320, nextRequest.current - performance.now()),
    );
    return () => {
      window.clearTimeout(timer);
      release();
    };
  }, [url, seconds, stream, nextRequest]);

  return (
    <canvas
      ref={canvas}
      hidden
      aria-label="目标画面"
      width={224}
      height={126}
      className="h-11 w-[4.875rem] shrink-0 rounded bg-black @lg:h-[4.5rem] @lg:w-32"
    />
  );
}
