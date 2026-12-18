import { useEffect, useRef, useState } from "react";
import { api, writeHeaders, type ApiSchemas } from "../api/client";
import { newIdempotencyKey } from "../lib/utils";
import { pointerHandlers } from "./handoffPointer";

export function ManualArea({
  id,
  lease,
  csrf,
  stop,
  done,
}: {
  id: string;
  lease: string;
  csrf: string;
  stop: () => void;
  done: () => void;
}) {
  const [frame, setFrame] = useState<ApiSchemas["HandoffFrame"]>();
  const pending = useRef<ApiSchemas["HandoffPointer"][]>([]);
  const drag = useRef<{ id: number; rect: DOMRect } | null>(null);
  const next = useRef(1);
  const deadline = useRef(0);
  const abort = useRef<AbortController | null>(null);
  function terminate() {
    abort.current?.abort();
    setFrame(undefined);
    stop();
  }
  const handlers = () =>
    pointerHandlers({
      generation: frame?.generation,
      pending,
      drag,
      next,
      deadline,
      stopped: () => !!abort.current?.signal.aborted,
      stop: terminate,
      released: () => setFrame(undefined),
    });
  useEffect(() => {
    const controller = new AbortController();
    abort.current = controller;
    const { signal } = controller;
    const stopped = () => signal.aborted;
    const path = { session_id: id };
    const header = { "X-Handoff-Lease": lease };
    let timer: number | undefined;
    let stale: number | undefined;
    let generation = "";
    let lastFrame = 0;
    const fail = () => {
      if (stopped()) return;
      controller.abort();
      setFrame(undefined);
      stop();
    };
    window.addEventListener("blur", fail, { signal });
    window.addEventListener("pagehide", fail, { signal });
    document.addEventListener(
      "visibilitychange",
      () => {
        if (document.hidden) fail();
      },
      { signal },
    );
    async function poll() {
      if (stopped()) return;
      if (document.hidden) return fail();
      const requestSignal = AbortSignal.any([signal, AbortSignal.timeout(1500)]);
      try {
        const event =
          drag.current && Date.now() - lastFrame > 150 ? undefined : pending.current.shift();
        if (event) {
          const { response } = await api.POST("/auth-sessions/{session_id}/handoff", {
            params: { path, header: { ...header, ...writeHeaders(csrf, newIdempotencyKey()) } },
            body: event,
            signal: requestSignal,
            redirect: "error",
          });
          if (stopped()) return;
          if (response.status !== 204) return fail();
          if (event.phase === "up") {
            done();
            return;
          }
        } else {
          const { data, response } = await api.GET("/auth-sessions/{session_id}/handoff", {
            params: { path, header },
            signal: requestSignal,
            cache: "no-store",
            redirect: "error",
          });
          if (stopped()) return;
          if (response.status === 204) {
            if (drag.current || pending.current.length) return fail();
            done();
            return;
          }
          if (!data || response.headers.get("cache-control") !== "no-store") return fail();
          const expires = Date.parse(data.expires_at);
          if (!(expires > Date.now()) || data.png.length > 699052) return fail();
          deadline.current = expires;
          window.clearTimeout(stale);
          stale = window.setTimeout(fail, Math.min(expires - Date.now(), 2000));
          if (data.generation !== generation) {
            if (generation || data.sequence !== 1) return fail();
            generation = data.generation;
          }
          lastFrame = Date.now();
          if (!pending.current.length || drag.current) setFrame(data);
        }
        if (event) {
          deadline.current = Date.now() + 1500;
          window.clearTimeout(stale);
          stale = window.setTimeout(fail, 1500);
        }
        timer = window.setTimeout(() => void poll(), event || pending.current.length ? 0 : 100);
      } catch {
        fail();
      }
    }
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.clearTimeout(stale);
    };
  }, [id, lease, csrf, stop, done]);
  return (
    <div>
      <p>{frame ? "请在下方完成抖音安全验证，验证通过后将继续获取二维码" : "正在核验操作…"}</p>
      {frame && <p className="mt-1">若显示 5100，说明拼图未加载，请先暂停拖动。</p>}
      {frame && (
        <img
          alt="本人操作区域"
          className="mx-auto my-3 max-w-full touch-none select-none"
          draggable={false}
          src={"data:image/png;base64," + frame.png}
          onError={terminate}
          onPointerDown={(e) => handlers().onPointerDown(e)}
          onPointerMove={(e) => handlers().onPointerMove(e)}
          onPointerUp={(e) => handlers().onPointerUp(e)}
          onPointerCancel={() => handlers().onPointerCancel()}
          onLostPointerCapture={() => handlers().onLostPointerCapture()}
        />
      )}
    </div>
  );
}
