import { useCallback, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { readTabValue } from "../../stores/tabState";
import { readSessionFilter } from "./sessionTasks";
import type { TranscriptPagination } from "./TranscriptSearch";

export const transcriptAnchorKey = "live.reading.transcriptAnchor";
const maxPages = 10;
type Anchor = { content: string; source: string; start: number; offset: number; comparison?: true };

// 修改依据本身不是正文。只有查看对照时才把它作为独立的阅读位置。
export function firstReadingRow(panel: HTMLDivElement, top: number, compare: boolean) {
  const rows = compare
    ? panel.querySelectorAll<HTMLElement>("article, [data-comparison-source]")
    : panel.getElementsByTagName("article");
  let lo = 0;
  let hi = rows.length;
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    const row = rows.item(mid);
    if (!row) return null;
    if (row.getBoundingClientRect().bottom <= top) lo = mid + 1;
    else hi = mid;
  }
  return rows.item(lo);
}

// 正文、候选词、搜索词和分页游标都不进入续读记录。
export function transcriptAnchor(
  panel: HTMLDivElement | null,
  content: string,
  lookupSource?: string,
): Anchor | null {
  if (!panel?.clientHeight || !readSessionFilter(content)) return null;
  const bounds = panel.getBoundingClientRect();
  const row = firstReadingRow(panel, bounds.top, panel.hasAttribute("data-reading-compare"));
  if (!row) return null;
  const evidence = row.dataset.comparisonSource;
  const ids = row.dataset.sourceSegmentIds?.split(" ");
  // 仅在显式定位的合句仍位于视口首行时保留次片。次片从零开始，不沿用首片字位。
  const secondary =
    lookupSource &&
    row.getAttribute("aria-current") === "true" &&
    ids?.[0] !== lookupSource &&
    ids?.includes(lookupSource)
      ? lookupSource
      : undefined;
  const source = readSessionFilter(evidence ?? secondary ?? ids?.[0] ?? null);
  const start = evidence || secondary ? 0 : Number(row.dataset.sourceCharStart);
  const offset = row.getBoundingClientRect().top - bounds.top;
  if (!source || !Number.isSafeInteger(start) || start < 0 || offset >= panel.clientHeight)
    return null;
  return evidence
    ? { content, source, start, offset, comparison: true }
    : { content, source, start, offset };
}

function validAnchor(value: unknown, content: string): value is Anchor {
  if (!value || typeof value !== "object") return false;
  const a = value as Partial<Record<keyof Anchor, unknown>>;
  return (
    a.content === content &&
    !!readSessionFilter(content) &&
    typeof a.source === "string" &&
    !!readSessionFilter(a.source) &&
    typeof a.start === "number" &&
    Number.isSafeInteger(a.start) &&
    a.start >= 0 &&
    typeof a.offset === "number" &&
    Number.isFinite(a.offset) &&
    (a.comparison === undefined || (a.comparison === true && a.start === 0))
  );
}

function locate(panel: HTMLDivElement, anchor: Anchor) {
  // 校对或重分句后，仍只在原始分片内查找包含旧句首的句子。
  let found: HTMLElement | undefined;
  for (const row of panel.getElementsByTagName("article")) {
    const ids = row.dataset.sourceSegmentIds?.split(" ");
    if (!ids?.includes(anchor.source)) continue;
    if (ids[0] === anchor.source && Number(row.dataset.sourceCharStart) > anchor.start) break;
    found = row;
  }
  if (!found) return null;
  // 只有当前仍有同源正文时才允许续读依据。若依据已撤下，回到原句开头。
  const proof =
    anchor.comparison &&
    Array.from(panel.querySelectorAll<HTMLElement>("[data-comparison-source]")).find(
      (node) => node.dataset.comparisonSource === anchor.source,
    );
  const rect = (proof || found).getBoundingClientRect();
  const oldOffset = anchor.comparison && !proof ? 0 : anchor.offset;
  const offset = Math.min(panel.clientHeight - 1, Math.max(1 - rect.height, oldOffset));
  return Math.max(0, panel.scrollTop + rect.top - panel.getBoundingClientRect().top - offset);
}

interface Options {
  tab: string | null;
  content: string;
  savedTop: number;
  root: RefObject<HTMLDivElement | null>;
  panel: RefObject<HTMLDivElement | null>;
  active: boolean;
  interrupted: boolean;
  pending: boolean;
  failed: boolean;
  hasMore: boolean;
  pagination: TranscriptPagination | undefined;
  hold: (reason: "manual") => void;
  scroll: (panel: HTMLDivElement, top: number) => void;
}

export function useTranscriptResume({
  tab,
  content,
  savedTop,
  root,
  panel,
  active,
  interrupted,
  pending,
  failed,
  hasMore,
  pagination,
  hold,
  scroll,
}: Options) {
  const [target] = useState(() => {
    if (!tab || !Number.isFinite(savedTop) || savedTop <= 0) return null;
    const visit = readTabValue<{ content?: unknown } | null>(tab, "live.reading.visit", null);
    return {
      tab,
      content: visit?.content ?? content,
      top: savedTop,
      anchor: readTabValue<unknown>(tab, transcriptAnchorKey, null),
    };
  });
  const finished = useRef(false);
  const requested = useRef(new Map<string, number>());
  const [notice, setNotice] = useState("");
  const cancel = useCallback(() => {
    finished.current = true;
    setNotice("");
  }, []);

  useLayoutEffect(() => {
    if (!target || finished.current) return;
    if (interrupted || target.tab !== tab) return cancel();
    const node = panel.current;
    if (!active || !node) return;
    const controls = new AbortController();
    for (const event of ["pointerdown", "click", "wheel", "touchstart", "keydown"]) {
      root.current?.addEventListener(event, cancel, { capture: true, signal: controls.signal });
    }
    const stop = (message: string) => {
      finished.current = true;
      setNotice(message);
    };
    const restore = () => {
      if (controls.signal.aborted || finished.current || !node.clientHeight) return;
      hold("manual");
      if (pending) return;
      if (failed) return stop("逐字稿未加载完整，暂时无法恢复上次阅读位置。");
      const { anchor } = target;
      if (target.content !== content || (anchor !== null && !validAnchor(anchor, content)))
        return stop("原逐字稿已更换或位置无效，请重新选择阅读位置。");
      const top = anchor ? locate(node, anchor) : target.top;
      const max = Math.max(0, node.scrollHeight - node.clientHeight);
      if (!anchor && !hasMore && top !== null && top > max + 1) {
        scroll(node, max);
        return stop("原阅读位置超出当前逐字稿范围，已显示末尾。");
      }
      if (top !== null && (top <= max + 1 || !hasMore)) {
        finished.current = true;
        scroll(node, Math.min(max, top));
        return;
      }
      if (!hasMore) return stop("上次阅读的原分片已不在逐字稿中，请重新选择阅读位置。");
      const cursor = pagination?.cursor;
      const seen = requested.current;
      if (cursor && seen.get(cursor) === pagination.count) return;
      if (!cursor) return stop("暂无可继续读取的分片，无法恢复上次阅读位置。");
      if (seen.has(cursor) || seen.size >= maxPages)
        return stop("尚未找到上次阅读位置，已暂停自动加载。可手动加载更多逐字稿。");
      seen.set(cursor, pagination.count);
      pagination.load();
    };
    restore();
    const observer =
      !node.clientHeight && typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(restore)
        : null;
    observer?.observe(node);
    return () => {
      observer?.disconnect();
      controls.abort();
    };
  }, [
    target,
    tab,
    content,
    root,
    panel,
    active,
    interrupted,
    pending,
    failed,
    hasMore,
    pagination,
    hold,
    scroll,
    cancel,
  ]);
  return { notice, cancel };
}
