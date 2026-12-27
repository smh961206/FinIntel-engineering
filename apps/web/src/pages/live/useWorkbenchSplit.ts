import { useEffect, useRef, useState, type RefObject } from "react";
import { recall, remember } from "./preferences";

const defaultSplit = 58;
const minSplit = 25;
const maxSplit = 75;

function measure(total: number) {
  // 与工作区的 48rem 断点、18rem 阅读区、22rem 媒体区和 0.75rem 把手一致。
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
  const narrow = total > 0 && total < 48 * rem;
  if (narrow || total <= 0) return { narrow, min: minSplit, max: maxSplit };
  return {
    narrow,
    min: Math.max(minSplit, ((18 * rem) / total) * 100),
    max: Math.min(maxSplit, ((total - 22.75 * rem) / total) * 100),
  };
}

function clamp(percent: number, range: ReturnType<typeof measure>) {
  return Math.min(range.max, Math.max(range.min, percent));
}

export function useWorkbenchSplit(root: RefObject<HTMLDivElement | null>) {
  const splitLayout = useRef<HTMLDivElement>(null);
  const splitDrag = useRef<{
    pointerId: number;
    startX: number;
    startWidth: number;
    preferred: number;
    total: number;
  } | null>(null);
  const [preferred, setPreferred] = useState(() => {
    const stored = recall("split", defaultSplit);
    return stored >= minSplit && stored <= maxSplit ? stored : defaultSplit;
  });
  // 临时变窄时只调整显示值，回到宽屏或关闭对照栏时恢复原选择。
  const [range, setRange] = useState(() => measure(0));
  const splitPercent = clamp(preferred, range);

  function commit(percent: number) {
    setPreferred(percent);
    remember("split", percent);
  }
  function resetSplit() {
    commit(defaultSplit);
  }

  useEffect(() => {
    const node = splitLayout.current;
    if (!node) return;
    const adjust = () => {
      if (node.clientWidth <= 0) return;
      const next = measure(node.clientWidth);
      setRange((prev) =>
        prev.narrow === next.narrow && prev.min === next.min && prev.max === next.max ? prev : next,
      );
    };
    adjust();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(adjust);
      observer.observe(node);
      return () => observer.disconnect();
    }
    window.addEventListener("resize", adjust);
    return () => window.removeEventListener("resize", adjust);
  }, []);

  function startSplit(event: React.PointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || splitDrag.current) return;
    const total = splitLayout.current?.clientWidth ?? 0;
    const left = root.current?.getBoundingClientRect().width ?? 0;
    if (total <= 0 || left <= 0 || measure(total).narrow) return;
    splitDrag.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startWidth: left,
      preferred,
      total,
    };
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      /* 旧浏览器或测试 DOM 不支持指针捕获时仍可拖动。 */
    }
    event.preventDefault();
  }

  function moveSplit(event: React.PointerEvent<HTMLDivElement>) {
    const drag = splitDrag.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const width = drag.startWidth + event.clientX - drag.startX;
    const next =
      event.clientX === drag.startX
        ? drag.preferred
        : clamp((width / drag.total) * 100, measure(drag.total));
    // 释放坐标可能比最后一个 pointermove 更新，直接保存本次计算的值。
    if (event.type === "pointerup") commit(next);
    else setPreferred(next);
  }

  function finishSplit(event: React.PointerEvent<HTMLDivElement>) {
    const drag = splitDrag.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    if (event.type === "pointerup") moveSplit(event);
    else setPreferred(drag.preferred);
    splitDrag.current = null;
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {
      /* 指针已由浏览器释放。 */
    }
  }

  function keyboardSplit(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Home") {
      event.preventDefault();
      resetSplit();
      return;
    }
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    const total = splitLayout.current?.clientWidth ?? 0;
    if (total <= 0) return;
    event.preventDefault();
    const bounds = measure(total);
    if (bounds.narrow) return;
    const step = event.shiftKey ? 4 : 2;
    const next = clamp(splitPercent + (event.key === "ArrowRight" ? step : -step), bounds);
    if (next !== splitPercent) commit(next);
  }

  return {
    splitLayout,
    splitPercent,
    narrow: range.narrow,
    separatorHandlers: {
      "aria-valuemin": Math.round(range.min),
      "aria-valuemax": Math.round(range.max),
      "aria-valuenow": Math.round(splitPercent),
      "aria-valuetext": "阅读区 " + String(Math.round(splitPercent)) + "%",
      onPointerDown: startSplit,
      onPointerMove: moveSplit,
      onPointerUp: finishSplit,
      onPointerCancel: finishSplit,
      onLostPointerCapture: finishSplit,
      onDoubleClick: resetSplit,
      onKeyDown: keyboardSplit,
    },
  };
}
