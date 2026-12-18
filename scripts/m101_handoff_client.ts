import type { components } from "../docs/development/M1-01/handoff.generated";

type Schema = components["schemas"];
type Input = Schema["Pointer"];
export interface Panel {
  take(): Input | "cancel" | null;
  render(
    mode: "waiting" | "manual" | "qr",
    image: string,
    generation: string,
    round: number,
  ): void;
  clearPanel(): void;
  stop(): void;
  readonly ended: boolean;
  deadline?(expires: number): void;
  unavailable?(): void;
}

export async function connect(csrf: string, panel: Panel, signal: AbortSignal) {
  if (signal.aborted) return;
  const { take, render, clearPanel, stop } = panel;
  const lease = Array.from(crypto.getRandomValues(new Uint8Array(32)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
  const path = "/api/v1/auth-sessions";
  let scan = "";
  let closed = false;
  let imageUrl = "";
  let imageTimer: number | undefined;
  function clearQr() {
    clearTimeout(imageTimer);
    if (imageUrl) {
      URL.revokeObjectURL(imageUrl);
      imageUrl = "";
      clearPanel();
    }
  }
  const controller = new AbortController();
  async function request(url: string, body?: object, cancel = false) {
    const headers = new Headers({ "X-Handoff-Lease": lease });
    if (body) {
      headers.set("Idempotency-Key", crypto.randomUUID());
      headers.set("X-CSRF-Token", csrf);
      headers.set("Content-Type", "application/json");
    }
    const result = await fetch(url, {
      method: body ? "POST" : "GET",
      headers,
      credentials: "same-origin",
      cache: "no-store",
      mode: "same-origin",
      redirect: "error",
      keepalive: cancel,
      body: body ? JSON.stringify(body) : null,
      signal: cancel
        ? AbortSignal.timeout(1000)
        : AbortSignal.any([controller.signal, AbortSignal.timeout(1800)]),
    });
    if (!closed && !cancel && result.status === 503) panel.unavailable?.();
    if (!result.ok || result.headers.get("Cache-Control") !== "no-store")
      throw Error();
    return result;
  }
  function cancel() {
    if (closed) return;
    closed = true;
    clearQr();
    stop();
    controller.abort();
    if (scan) void request(scan + "/cancel", {}, true).catch(() => {});
  }
  signal.addEventListener("abort", cancel, {
    once: true,
    signal: controller.signal,
  });
  for (const event of ["pagehide", "blur"])
    window.addEventListener(event, cancel, { signal: controller.signal });
  document.addEventListener(
    "visibilitychange",
    () => {
      if (document.hidden) cancel();
    },
    { signal: controller.signal },
  );
  try {
    const session: Schema["AuthSession"] = await (
      await request(path, { platform: "douyin" })
    ).json();
    if (
      session.platform !== "douyin" ||
      session.state !== "pending" ||
      !/^[a-f0-9-]{36}$/.test(session.id)
    )
      throw Error();
    scan = path + "/" + session.id;
    const url = scan + "/handoff";
    const expires = Date.parse(session.expires_at);
    if (closed) return;
    panel.deadline?.(expires);
    let last = "";
    let round = 0;
    while (!closed && !panel.ended && Date.now() < expires) {
      const event = take();
      if (event === "cancel") break;
      if (event) {
        if ((await request(url, event)).status !== 204) throw Error();
      } else {
        const response = await request(url);
        if (closed || panel.ended) break;
        if (response.status === 204) {
          const phase = response.headers.get("X-Handoff-Phase");
          if (phase === "waiting") {
            clearQr();
            render("waiting", "", "", round);
          } else if (phase !== "qr") throw Error();
          else if (!imageUrl) {
            const requested = Date.now();
            const qr = await request(scan + "/qr");
            if (qr.headers.get("content-type") !== "image/png") throw Error();
            const blob = await qr.blob();
            // 下载期间可能已再次转入本人操作，禁止发布上一阶段的迟到图片。
            const current = await request(url);
            if (current.status === 200) continue;
            if (current.status !== 204) throw Error();
            const confirmed = current.headers.get("X-Handoff-Phase");
            if (confirmed === "waiting") {
              render("waiting", "", "", round);
              continue;
            }
            if (confirmed !== "qr") throw Error();
            const remaining = Math.min(expires, requested + 2000) - Date.now();
            if (
              closed ||
              panel.ended ||
              blob.size > 524288 ||
              !blob.size ||
              remaining <= 0
            )
              throw Error();
            imageUrl = URL.createObjectURL(blob);
            render("qr", imageUrl, "", round);
            imageTimer = window.setTimeout(clearQr, remaining);
          }
          await new Promise((resolve) => setTimeout(resolve, 120));
          continue;
        }
        clearQr();
        const frame: Schema["Frame"] = await response.json();
        if (
          !/^[a-f0-9]{32}$/.test(frame.generation) ||
          frame.png.length > 699052 ||
          !(
            Date.now() < Date.parse(frame.expires_at) &&
            Date.parse(frame.expires_at) <= expires
          )
        )
          throw Error();
        if (closed || panel.ended) break;
        if (last !== frame.generation) {
          if (frame.sequence !== 1) throw Error();
          last = frame.generation;
          render("manual", "data:image/png;base64," + frame.png, last, ++round);
        }
      }
      await new Promise((resolve) => setTimeout(resolve, event ? 10 : 90));
    }
  } finally {
    cancel();
  }
}
