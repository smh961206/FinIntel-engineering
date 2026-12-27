import { useEffectEvent, useLayoutEffect, type RefObject } from "react";
import { useLayoutStore } from "../stores/layoutStore";
import { readTabValue, useTabIdentity } from "../stores/tabState";

export type PromptPositionKey = { stage: string; revision: string };

type Position = {
  revision: string;
  start: number;
  end: number;
  direction: HTMLTextAreaElement["selectionDirection"];
  line: number;
  fraction: number;
  progress: number;
};

function isPosition(raw: unknown, revision: string, length: number): raw is Position {
  if (!raw || typeof raw !== "object") return false;
  const p = raw as Position;
  return (
    p.revision === revision &&
    Number.isInteger(p.start) &&
    Number.isInteger(p.end) &&
    p.start >= 0 &&
    p.start <= p.end &&
    p.end <= length &&
    ["forward", "backward", "none"].includes(p.direction) &&
    Number.isInteger(p.line) &&
    p.line >= -1 &&
    p.line <= length &&
    [p.fraction, p.progress].every((n) => Number.isFinite(n) && n >= 0 && n <= 1)
  );
}

// 宽度变化会重新折行。以第一条可见逻辑行及行内比例为锚点，不记录文本。
function anchor(field: HTMLTextAreaElement, layer: HTMLElement | null) {
  const rows = layer?.children;
  let line = -1;
  let end = rows?.length ?? 0;
  while (line + 1 < end && rows) {
    const middle = Math.floor((line + end) / 2);
    const row = rows[middle];
    if (row instanceof HTMLElement && row.offsetTop <= field.scrollTop) line = middle;
    else end = middle;
  }
  const row = rows?.[line];
  return {
    line,
    fraction:
      row instanceof HTMLElement && row.offsetHeight
        ? Math.min(1, (field.scrollTop - row.offsetTop) / row.offsetHeight)
        : 0,
    progress: field.scrollTop / Math.max(1, field.scrollHeight - field.clientHeight),
  };
}

function align(
  field: HTMLTextAreaElement,
  layer: HTMLElement | null,
  point: ReturnType<typeof anchor>,
) {
  const row = layer?.children[point.line];
  field.scrollTop =
    row instanceof HTMLElement && row.offsetHeight
      ? row.offsetTop + row.offsetHeight * point.fraction
      : point.progress * Math.max(0, field.scrollHeight - field.clientHeight);
  if (layer) layer.scrollTop = field.scrollTop;
}

export function usePromptPosition(
  input: RefObject<HTMLTextAreaElement | null>,
  mirror: RefObject<HTMLDivElement | null>,
  position: PromptPositionKey | undefined,
) {
  const tab = useTabIdentity();
  const stage = position?.stage;
  // 编辑时副本标识会变化，只在进入编辑器时恢复，离开时取最后一次编辑的标识。
  const revision = useEffectEvent(() => position?.revision);
  useLayoutEffect(() => {
    const field = input.current;
    const initial = revision();
    if (!field || !tab || !stage || !initial) return;
    const key = "prompt-position:" + stage;
    const saved = readTabValue<unknown>(tab, key, null);
    if (isPosition(saved, initial, field.value.length)) {
      field.setSelectionRange(saved.start, saved.end, saved.direction);
      align(field, mirror.current, saved);
    }
    let point = anchor(field, mirror.current);
    let width = field.clientWidth;
    const track = () => {
      if (field.clientWidth === width) point = anchor(field, mirror.current);
    };
    const observer =
      typeof ResizeObserver === "undefined"
        ? null
        : new ResizeObserver(() => {
            if (!field.clientWidth || field.clientWidth === width) return;
            width = field.clientWidth;
            align(field, mirror.current, point);
          });
    observer?.observe(field);
    field.addEventListener("scroll", track);

    // 只在离开或刷新时写入标签状态，避免滚动、选择和打字时额外序列化整个工作区。
    const remember = () => {
      const current = revision();
      if (!current) return;
      const data: Position = {
        revision: current,
        start: field.selectionStart,
        end: field.selectionEnd,
        direction: field.selectionDirection,
        ...anchor(field, mirror.current),
      };
      useLayoutStore.getState().setTabValue(tab, key, JSON.stringify(data));
    };
    window.addEventListener("pagehide", remember);
    return () => {
      remember();
      observer?.disconnect();
      field.removeEventListener("scroll", track);
      window.removeEventListener("pagehide", remember);
    };
  }, [input, mirror, stage, tab]);
}
