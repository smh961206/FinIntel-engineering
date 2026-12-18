import { api } from "./client";

function required<T>(data: T | undefined) {
  if (data == null) throw new Error("直播接口未返回数据");
  return data;
}

function page(cursor: string | null) {
  return { limit: 100, ...(cursor ? { cursor } : {}) };
}

export async function listLive(cursor: string | null, signal: AbortSignal) {
  return required(
    (await api.GET("/live-sessions", { params: { query: page(cursor) }, signal })).data,
  );
}

export async function getLive(session_id: string, signal: AbortSignal) {
  const session = required(
    (await api.GET("/live-sessions/{session_id}", { params: { path: { session_id } }, signal }))
      .data,
  );
  if (session.id !== session_id) throw new Error("直播会话不匹配");
  return session;
}

export async function getTranscript(
  content_id: string,
  cursor: string | null,
  signal: AbortSignal,
) {
  return required(
    (
      await api.GET("/contents/{content_id}/transcript", {
        params: { path: { content_id }, query: page(cursor) },
        signal,
      })
    ).data,
  );
}

export async function getTimeline(content_id: string, signal: AbortSignal) {
  const timeline = required(
    (await api.GET("/contents/{content_id}/timeline", { params: { path: { content_id } }, signal }))
      .data,
  );
  if (timeline.content_id !== content_id) throw new Error("时间轴内容不匹配");
  return timeline;
}

export async function listMonitors(signal: AbortSignal) {
  return required((await api.GET("/live-monitors", { signal })).data).items;
}
