import { api } from "./client";

export class RecordingStopError extends Error {
  constructor(
    message: string,
    readonly failed = false,
  ) {
    super(message);
  }
}

export async function recordingStopState(sessionId: string) {
  const { data } = await api.GET("/live-sessions/{session_id}/recording-stop", {
    params: { path: { session_id: sessionId } },
    signal: AbortSignal.timeout(10000),
    cache: "no-store",
  });
  return data?.state;
}

export async function stopRecording(sessionId: string, csrf: string) {
  const deadline = Date.now() + 60000;

  const { data } = await api.PUT("/live-sessions/{session_id}/recording-stop", {
    params: { path: { session_id: sessionId }, header: { "X-CSRF-Token": csrf } },
    signal: AbortSignal.timeout(10000),
  });
  let state: Awaited<ReturnType<typeof recordingStopState>> = data?.state;
  for (;;) {
    if (state === "STOPPED") return;
    if (state !== "STOPPING") {
      throw new RecordingStopError(
        "未确认录像封存成功，后续操作已取消，请检查本场录制。",
        state === "FAILED",
      );
    }
    if (Date.now() >= deadline) break;
    await new Promise((resolve) => setTimeout(resolve, 1500));
    state = await recordingStopState(sessionId);
  }
  throw new RecordingStopError("停录尚未确认，未执行后续操作。请检查本场录制后重试。");
}
