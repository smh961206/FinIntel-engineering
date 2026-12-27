import { api, type ApiSchemas, writeHeaders } from "./client";
import { newIdempotencyKey } from "../lib/utils";

export async function reprocessStage(
  session: string,
  csrf: string,
  body: ApiSchemas["LiveReprocessRequest"],
) {
  const { data } = await api.POST("/live-sessions/{session_id}/reprocess", {
    params: {
      path: { session_id: session },
      header: writeHeaders(csrf, body.confirm ?? newIdempotencyKey()),
    },
    body,
    signal: AbortSignal.timeout(20000),
  });
  if (
    !data ||
    !/^[a-f0-9]{64}$/.test(data.digest) ||
    ![data.scope, data.impact, data.cost].every(
      (text) => typeof text === "string" && text.trim(),
    ) ||
    (body.confirm ? data.digest !== body.confirm || !data.task_id : data.task_id !== null)
  ) {
    throw new Error("无法核验处理回执");
  }
  return data;
}
