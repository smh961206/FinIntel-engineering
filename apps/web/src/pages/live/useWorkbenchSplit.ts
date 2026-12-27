import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { recall, remember } from "./preferences";

function clampedSplit(percent: number, total: number) {
  const minLeft = 18 * 16;
  const minRight = 22 * 16;
  const splitter = 12;
  if (total < minLeft + minRight + splitter) return Math.min(75, Math.max(25, percent));
  return Math.min(
    ((total - splitter - minRight) / total) * 100,
    Math.max((minLeft / total) * 100, percent),
  );
}

export function useWorkbenchSplit(root: RefObject<HTMLDivElement | null>) {
  const splitLayout = useRef<HTMLDivElement>(null);
  const splitDrag = useRef<{
    pointerId: number;
    startX: number;
    startWidth: number;
    total: number;
  } | null>(null);
  const [splitPercent, setSplitPercent] = useState(() => {
    const stored = recall("split", 42);
    return stored >= 25 && stored <= 75 ? stored : 42;
  });
  const splitPercentRef = useRef(splitPercent);

  const applySplit = useCallback((percent: number, total: number) => {
    const next = clampedSplit(percent, total);
    splitPercentRef.current = next;
    setSplitPercent(next);
  }, []);

  function resetSplit() {
    const total = splitLayout.current?.clientWidth ?? 0;
    if (total > 0) applySplit(42, total);
    else {
      splitPercentRef.current = 42;
      setSplitPercent(42);
    }
    remember("split", splitPercentRef.current);
  }

  useEffect(() => {
    const node = splitLayout.current;
    if (!node) return;
    const adjust = () => {
      if (node.clientWidth > 0) applySplit(splitPercentRef.current, node.clientWidth);
    };
    adjust();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(adjust);
      observer.observe(node);
      return () => observer.disconnect();
    }
    window.addEventListener("resize", adjust);
    return () => window.removeEventListener("resize", adjust);
  }, [applySplit]);

  function startSplit(event: React.PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    const total = splitLayout.current?.clientWidth ?? 0;
    const left = root.current?.getBoundingClientRect().width ?? 0;
    if (total <= 0 || left <= 0) return;
    splitDrag.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startWidth: left,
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
    applySplit((width / drag.total) * 100, drag.total);
  }

  function finishSplit(event: React.PointerEvent<HTMLDivElement>) {
    const drag = splitDrag.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    if (event.type === "pointerup") moveSplit(event);
    splitDrag.current = null;
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {
      /* 指针已由浏览器释放。 */
    }
    remember("split", splitPercentRef.current);
  }

  function keyboardSplit(event: React.KeyboardEvent<HTMLDivElement>) {
    const total = splitLayout.current?.clientWidth ?? 0;
    if (event.key === "Home") {
      event.preventDefault();
      resetSplit();
      return;
    }
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    if (total <= 0) return;
    event.preventDefault();
    const step = event.shiftKey ? 4 : 2;
    applySplit(splitPercentRef.current + (event.key === "ArrowRight" ? step : -step), total);
    remember("split", splitPercentRef.current);
  }

  return {
    splitLayout,
    splitPercent,
    separatorHandlers: {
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
