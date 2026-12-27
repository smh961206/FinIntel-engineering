import { isComposingKey } from "../../lib/isComposingKey";

// 页面和进度条必须遵守相同的输入法、选区与快捷键边界。
export function playbackKeyBlocked(event: KeyboardEvent) {
  return (
    event.defaultPrevented ||
    event.ctrlKey ||
    event.altKey ||
    event.metaKey ||
    isComposingKey(event) ||
    !!document.querySelector('[role="dialog"],[role="alertdialog"]') ||
    window.getSelection()?.isCollapsed === false
  );
}

export function playbackArrowTarget(
  event: KeyboardEvent,
  position: number,
  origin: number,
  end: number,
) {
  if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return null;
  const step = event.shiftKey ? 30_000 : 5_000;
  return Math.min(end, Math.max(origin, position + (event.key === "ArrowLeft" ? -step : step)));
}
