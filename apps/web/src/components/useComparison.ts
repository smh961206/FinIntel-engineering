import { useRef, useState, useLayoutEffect, type RefObject } from "react";
import { canReopenTab } from "../stores/closedTabPath";
import { tabIdentity, type AppTab } from "../stores/layoutStore";
export const minPanel = 360;
export const handleWidth = 16;

// 只在右侧挂载可独立读取的详情。不能复制有提交副作用的表单和播放器。
export function comparisonLabel(path: string, current: string) {
  if (!/^\/tasks\/[^/]+$/.test(tabIdentity(path)) || !canReopenTab(path)) return null;
  return tabIdentity(path) === current ? "复制视图并对照" : "与当前页并排对照";
}

export interface Comparison {
  left: string;
  path: string;
}

export function useComparison(
  identity: string,
  tabs: readonly AppTab[],
  frame: RefObject<HTMLDivElement | null>,
) {
  const [width, setWidth] = useState(0);
  const [pair, setPair] = useState<Comparison | null>(null);
  const copies = useRef(new Map<string, number>());
  useLayoutEffect(() => {
    const el = frame.current;
    if (!el) return;
    const measure = () => setWidth(el.clientWidth);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [frame]);
  const available = width >= minPanel * 2 + handleWidth;
  const active = available && pair?.left === identity && tabs.some((tab) => tab.path === pair.path);
  useLayoutEffect(() => {
    if (pair && !active) setPair(null);
    for (const key of copies.current.keys()) {
      if (!tabs.some((tab) => tabIdentity(tab.path) === key)) copies.current.delete(key);
    }
  }, [active, pair, tabs]);
  function open(path: string) {
    if (comparisonLabel(path, identity)) setPair({ left: identity, path });
  }
  const exit = () => {
    setPair(null);
    document.getElementById("app-workspace")?.focus({ preventScroll: true });
  };
  return { open: available ? open : undefined, pair: active ? pair : null, width, copies, exit };
}
