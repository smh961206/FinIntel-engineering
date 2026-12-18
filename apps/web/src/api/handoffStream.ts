import { api, type ApiSchemas } from "./client";

// 私有 SSE 只接受约定的单行 JSON 事件，不自动重连或重放输入。
export async function* handoffStream(id: string, lease: string, signal: AbortSignal) {
  const { data, response } = await api.GET("/auth-sessions/{session_id}/handoff", {
    params: { path: { session_id: id }, header: { "X-Handoff-Lease": lease } },
    headers: { Accept: "text/event-stream" },
    parseAs: "stream",
    cache: "no-store",
    redirect: "error",
    signal,
  });
  if (
    !data ||
    response.headers.get("content-type")?.split(";")[0] !== "text/event-stream" ||
    response.headers.get("cache-control") !== "no-store"
  )
    throw new Error("验证画面流不可用");
  const reader = data.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let buffer = "";
  try {
    while (!signal.aborted) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      let end: number;
      while ((end = buffer.indexOf("\n\n")) !== -1) {
        if (end > 710000) throw new Error("验证事件过大");
        const match = /^event: (frame|valid|hold|done)\ndata: (.+)$/.exec(buffer.slice(0, end));
        buffer = buffer.slice(end + 2);
        if (!match?.[2]) throw new Error("验证事件无效");
        const value: unknown = JSON.parse(match[2]);
        switch (match[1]) {
          case "frame": {
            const frame = value as ApiSchemas["HandoffFrame"] | null;
            if (
              !frame ||
              typeof frame.png !== "string" ||
              frame.png.length > 699052 ||
              !/^[a-f0-9]{32}$/.test(frame.generation) ||
              !Number.isInteger(frame.sequence) ||
              frame.sequence < 1 ||
              frame.sequence > 512
            )
              throw new Error("验证画面无效");
            yield { type: "frame", frame } as const;
            break;
          }
          case "valid":
            if (typeof value !== "string") throw new Error("有效期无效");
            yield { type: "valid", expires: value } as const;
            break;
          case "hold":
            yield { type: "hold" } as const;
            break;
          case "done":
            yield { type: "done" } as const;
            return;
        }
      }
      if (buffer.length > 710000) throw new Error("验证事件过大");
    }
    if (!signal.aborted) throw new Error("验证画面流已断开");
  } finally {
    await reader.cancel().catch(() => {});
  }
}
