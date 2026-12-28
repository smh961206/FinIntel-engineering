import type { operations } from "./schema";
import { api, type ApiSchemas } from "./client";

export const TRANSIENT_MEDIA_USE_BLOCKER = "本场录像仍被播放、转写或导出使用，请稍后再删除。";

function required<T>(data: T | undefined) {
  if (data == null) throw new Error("直播接口未返回数据");
  return data;
}

function page(cursor: string | null) {
  return { limit: 100, ...(cursor ? { cursor } : {}) };
}

export type LiveListFilters = Omit<
  NonNullable<operations["listLive"]["parameters"]["query"]>,
  "cursor"
>;

export async function listLive(
  cursor: string | null,
  signal: AbortSignal,
  filters: LiveListFilters = {},
) {
  return required(
    (
      await api.GET("/live-sessions", {
        params: {
          query: {
            ...page(cursor),
            ...filters,
          },
        },
        signal,
      })
    ).data,
  );
}

export async function getLive(session_id: string, signal: AbortSignal, processing = false) {
  const session = required(
    (
      await api.GET("/live-sessions/{session_id}", {
        params: {
          path: { session_id },
          ...(processing ? { query: { include_processing: true } } : {}),
        },
        signal,
      })
    ).data,
  );
  if (session.id !== session_id) throw new Error("直播会话不匹配");
  return session;
}

export async function getTranscript(
  content_id: string,
  cursor: string | null,
  signal: AbortSignal,
  view: "reading" | "text" = "text",
  range?: Pick<
    NonNullable<operations["getTranscriptSegments"]["parameters"]["query"]>,
    "part_no" | "from_ms" | "to_ms"
  >,
) {
  return required(
    (
      await api.GET("/contents/{content_id}/transcript", {
        params: {
          path: { content_id },
          query: { ...page(cursor), ...range, ...(view === "reading" && { include_raw: true }) },
        },
        signal,
      })
    ).data,
  );
}

export async function getLiveSummary(content_id: string, signal: AbortSignal) {
  const { data, response } = await api.GET("/contents/{content_id}/live-summary", {
    params: { path: { content_id } },
    signal,
  });
  if (response.status === 204) return null;
  const summary = required(data);
  if (summary.content_id !== content_id) throw new Error("总结内容不匹配");
  return summary;
}

export async function getTimeline(content_id: string, signal: AbortSignal) {
  const { data, response } = await api.GET("/contents/{content_id}/timeline", {
    params: { path: { content_id } },
    signal,
  });
  if (response.status === 204) return null;
  const timeline = required(data);
  if (timeline.content_id !== content_id) throw new Error("时间轴内容不匹配");
  return timeline;
}

export async function listMonitors(signal: AbortSignal) {
  return required((await api.GET("/live-monitors", { signal })).data).items;
}

export async function getPlayback(session_id: string, signal: AbortSignal) {
  const playback = required(
    (
      await api.GET("/live-sessions/{session_id}/playback", {
        params: { path: { session_id } },
        signal,
      })
    ).data,
  );
  if (playback.session_id !== session_id) throw new Error("回放会话不匹配");
  let end = 0;
  for (const span of playback.items) {
    if (
      !Number.isSafeInteger(span.start_ms) ||
      span.start_ms < end ||
      (span.end_ms === null
        ? span.kind !== "GAP"
        : !Number.isSafeInteger(span.end_ms) || span.end_ms <= span.start_ms) ||
      (span.kind === "VIDEO" ? !span.segment_id : span.segment_id !== null)
    ) {
      throw new Error("录像时间范围无效");
    }
    end = span.end_ms ?? Infinity;
  }
  let gapEnd = 0;
  for (const gap of playback.media_gaps ?? []) {
    if (
      gap.kind !== "GAP" ||
      gap.segment_id !== null ||
      gap.end_ms === null ||
      !Number.isSafeInteger(gap.start_ms) ||
      !Number.isSafeInteger(gap.end_ms) ||
      gap.start_ms < gapEnd ||
      gap.end_ms <= gap.start_ms ||
      gap.end_ms > end
    ) {
      throw new Error("媒体缺口时间范围无效");
    }
    gapEnd = gap.end_ms;
  }
  const live = playback.live;
  if (
    live &&
    (!live.run_id ||
      !Number.isSafeInteger(live.start_ms) ||
      live.start_ms < end ||
      !Number.isSafeInteger(live.end_ms) ||
      live.end_ms <= live.start_ms)
  ) {
    throw new Error("直播时间范围无效");
  }
  return playback;
}

export function expectsLiveMedia(session: ApiSchemas["LiveSession"]) {
  return (
    !session.ended_at &&
    !["CLOSED", "INTERRUPTED"].includes(session.session_state) &&
    session.recording_stop_reason !== "MANUAL" &&
    ["STARTING", "RECORDING", "RETRY_WAIT", "RECONNECT_WAIT"].includes(session.recording_state)
  );
}

export function livePlaybackInterval(session: ApiSchemas["LiveSession"], hasWindow = false) {
  // 停录详情可能先到。撤下旧的直播窗口后才切回低频或结束刷新。
  if (hasWindow || session.recording_validation_state === "PENDING") return 5000;
  if (session.ended_at) return false;
  return expectsLiveMedia(session) ? 5000 : 30000;
}

export function liveDetailInterval(session?: ApiSchemas["LiveSession"]) {
  // 回放派生等占用只在单次请求内短暂存在，释放后应尽快重新开放删除。
  if (session?.delete_blocker === TRANSIENT_MEDIA_USE_BLOCKER) return 1000;
  if (session?.stage_health?.some((stage) => stage.pending + stage.running > 0)) return 5000;
  if (session?.recording_validation_state === "PENDING") return 5000;
  if (
    session?.analysis_progress &&
    ["WAITING", "PROCESSING"].includes(session.analysis_progress.summary_state)
  )
    return 5000;
  if (session?.session_state === "CLOSED" && session.analysis_progress?.summary_state === "FAILED")
    return 30000;
  if (session?.session_state === "CLOSED")
    return ["PENDING", "RUNNING"].includes(session.ai_state) ? 5000 : false;
  if (session?.session_state === "INTERRUPTED" && session.delete_blocker === null) return false;
  return session && expectsLiveMedia(session) ? 5000 : 30000;
}
