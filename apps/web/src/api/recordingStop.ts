import { api } from "./client";

export class RecordingStopError extends Error {}

export async function stopRecording(sessionId: string, csrf: string) {
  const deadline = Date.now() + 60000;
  do {
    const { data } = await api.PUT("/live-sessions/{session_id}/recording-stop", {
      params: { path: { session_id: sessionId }, header: { "X-CSRF-Token": csrf } },
      signal: AbortSignal.timeout(10000),
    });
    if (data?.state === "STOPPED") return;
    if (data?.state !== "STOPPING") {
      throw new RecordingStopError("未确认录像封存成功，后续操作已取消，请检查本场录制。");
    }
    await new Promise((resolve) => setTimeout(resolve, 1500));
  } while (Date.now() < deadline);
  throw new RecordingStopError("停录尚未确认，未执行后续操作。请检查本场录制后重试。");
}
