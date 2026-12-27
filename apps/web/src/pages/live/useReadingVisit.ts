import { useEffect, useRef } from "react";
import { useLocation } from "react-router-dom";
import { isProblemError, type ApiSchemas } from "../../api/client";
import { useSession } from "../../session/SessionProvider";
import { useLayoutStore } from "../../stores/layoutStore";
import { useTabIdentity } from "../../stores/tabState";
import { recall } from "./preferences";
import { readingPanels, type PanelName } from "./sessionPresentation";

type Session = ApiSchemas["LiveSession"];
const key = "live.reading.visit";
const identifier = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
type Visit = { content: string; revision: number; opened: number };
export type ReadingEntry = {
  id: string;
  path: string;
  raw: string | undefined;
  visit: Visit | null;
  panel: PanelName | undefined;
  playback: boolean;
};

export function lostAccess(error: unknown) {
  return isProblemError(error) && [401, 403, 404].includes(error.status);
}

export function noReading(session: Session) {
  return (
    session.recording_state === "NOT_RECORDED" ||
    (session.recording_state === "PERMISSION_REVIEW" && session.recorded_ms === 0)
  );
}

// 只清掉本模块的访问记录。保留原标签的独立偏好，不把旧请求的结果写到新访问上。
export function forgetVisit(path: string, raw: string | undefined) {
  const { viewStates, setTabValue } = useLayoutStore.getState();
  const view = viewStates[path];
  if (view && view.values[key] === raw && raw !== "null") setTabValue(path, key, "null");
}

export function useReadingVisit(session: Session | undefined, error: unknown) {
  const tab = useTabIdentity();
  const { pathname } = useLocation();
  const { isCurrentSession } = useSession();
  const recorded = useRef<string | null>(null);
  useEffect(() => {
    if (!tab || pathname !== tab || !isCurrentSession()) {
      recorded.current = null;
      return;
    }
    const { viewStates, setTabValue } = useLayoutStore.getState();
    if (lostAccess(error) || (session && noReading(session))) {
      forgetVisit(tab, viewStates[tab]?.values[key]);
      recorded.current = null;
      return;
    }
    if (
      !session ||
      error ||
      recorded.current === tab ||
      tab !== "/live/" + session.id ||
      !identifier.test(session.id) ||
      !identifier.test(session.content_id)
    )
      return;
    // 场次修订号不是原文版本。轮询不刷新上次访问时间，也不将旧位置标为已复核。
    recorded.current = tab;
    const visit: Visit = {
      content: session.content_id,
      revision: session.revision,
      opened: Date.now(),
    };
    setTabValue(tab, key, JSON.stringify(visit));
  }, [tab, pathname, session, error, isCurrentSession]);
}

function decode(value: string | undefined): unknown {
  if (!value) return null;
  try {
    return JSON.parse(value);
  } catch {
    return null;
  }
}

function readVisit(raw: string | undefined): Visit | null {
  const value = decode(raw);
  if (
    !value ||
    typeof value !== "object" ||
    !("content" in value) ||
    typeof value.content !== "string" ||
    !identifier.test(value.content) ||
    !("revision" in value) ||
    typeof value.revision !== "number" ||
    !Number.isSafeInteger(value.revision) ||
    value.revision < 0 ||
    !("opened" in value) ||
    typeof value.opened !== "number" ||
    !Number.isSafeInteger(value.opened) ||
    value.opened <= 0 ||
    value.opened > Date.now()
  )
    return null;
  return { content: value.content, revision: value.revision, opened: value.opened };
}

export function recentReadings(): ReadingEntry[] {
  const { viewStates, tabHistory } = useLayoutStore.getState();
  const history = new Set(tabHistory);
  const entries: ReadingEntry[] = [];
  // 旧记录没有访问时间，仅沿用已打开标签的访问顺序。绝不扫描浏览器存储中的其他键。
  for (const path of new Set([...history, ...Object.keys(viewStates)])) {
    const id = path.slice("/live/".length);
    if (!path.startsWith("/live/") || !identifier.test(id)) continue;
    const values = viewStates[path]?.values;
    const raw = values?.[key];
    const visit = readVisit(raw);
    if (!visit && (raw !== undefined || !history.has(path))) continue;
    const choice = decode(values?.["live.reading.panel"]);
    const scroll = decode(values?.["live.reading.transcriptScroll"]);
    const panel =
      readingPanels(true).find((name) => name === choice) ??
      (typeof scroll === "number" && Number.isFinite(scroll) && scroll > 0 ? "逐字稿" : undefined);
    const position = recall("position." + id, -1);
    const playback = Number.isFinite(position) && position > 0;
    if (panel || playback) entries.push({ id, path, raw, visit, panel, playback });
  }
  return entries.sort((a, b) => (b.visit?.opened ?? 0) - (a.visit?.opened ?? 0)).slice(0, 3);
}
