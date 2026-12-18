import { InlineLoading } from "./ui/skeleton";
import { useEffect, useRef, useState, type PointerEvent } from "react";
import { api, isProblemError, writeHeaders, type ApiSchemas } from "../api/client";
import { handoffStream } from "../api/handoffStream";
import { newIdempotencyKey } from "../lib/utils";
import { pointerHandlers, hitControl, relativePoint, type Drag } from "./handoffPointer";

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
  stop: (reason?: string) => void;
  done: () => void;
}) {
  const [frame, setFrame] = useState<ApiSchemas["HandoffFrame"]>();
  const locked = useRef(false);
  const wake = useRef<() => void>(() => {});
  const pending = useRef<ApiSchemas["HandoffPointer"][]>([]);
  const drag = useRef<Drag | null>(null);
  const next = useRef(1);
  const deadline = useRef(0);
  const abort = useRef<AbortController | null>(null);
  const captureTimer = useRef<number | undefined>(undefined);
  function clearCaptureTimer() {
    window.clearTimeout(captureTimer.current);
    captureTimer.current = undefined;
  }
  function terminate(reason?: string) {
    if (abort.current?.signal.aborted) return;
    clearCaptureTimer();
    drag.current = null;
    abort.current?.abort();
    setFrame(undefined);
    stop(reason);
  }
  function recoverCapture(event: PointerEvent<HTMLDivElement>) {
    const active = drag.current;
    const surface = event.currentTarget;
    if (
      !active ||
      event.pointerId !== active.id ||
      !event.isTrusted ||
      !event.isPrimary ||
      surface.hasPointerCapture(active.id) ||
      captureTimer.current !== undefined
    )
      return;
    // 捕获变化不代表用户已经松手。等待原指针的真实事件，不在窗口上接管其它操作。
    captureTimer.current = window.setTimeout(() => {
      if (drag.current === active) terminate("未收到后续拖动或松手事件，请重新扫码。");
    }, 2000);
    if (event.buttons === 1 && surface.isConnected) {
      try {
        surface.setPointerCapture(active.id);
      } catch {
        // 指针可能已结束，仍允许已在派送中的真实松手事件到达。
      }
    }
  }
  const handlers = () =>
    pointerHandlers({
      generation: frame?.generation,
      controls: frame?.controls ?? [],
      pending,
      drag,
      next,
      deadline,
      stopped: () => locked.current || !!abort.current?.signal.aborted,
      stop: terminate,
      wake: () => wake.current(),
      released: () => {
        clearCaptureTimer();
        locked.current = true;
        setFrame((old) => old && { ...old, controls: [] });
      },
    });
  useEffect(() => {
    const controller = new AbortController();
    abort.current = controller;
    const { signal } = controller;
    const stopped = () => signal.aborted;
    const path = { session_id: id };
    const header = { "X-Handoff-Lease": lease };
    let timer: number | undefined;
    let generation = "";
    let released = false;
    let sending: Promise<void> | undefined;
    const fail = (reason = "验证画面已失效，请重新扫码。") => {
      if (stopped()) return;
      controller.abort();
      setFrame(undefined);
      stop(reason);
    };
    window.addEventListener("pagehide", () => fail("已离开扫码页面。"), { signal });
    function renew(expires: string) {
      const remaining = Date.parse(expires) - Date.now();
      if (!Number.isFinite(remaining) || remaining <= 0) throw new Error("验证画面已过期");
      const ttl = Math.min(remaining, 2000);
      deadline.current = Date.now() + ttl;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => fail("验证画面连接超时，请重新扫码。"), ttl);
    }
    async function send() {
      while (!stopped() && pending.current.length) {
        const event = pending.current.shift();
        if (!event) return;
        const { response } = await api.POST("/auth-sessions/{session_id}/handoff", {
          params: { path, header: { ...header, ...writeHeaders(csrf, newIdempotencyKey()) } },
          body: event,
          signal: AbortSignal.any([signal, AbortSignal.timeout(1500)]),
          redirect: "error",
        });
        if (stopped()) return;
        if (response.status !== 204) return fail();
        if (event.phase === "up") released = true;
      }
    }
    wake.current = () => {
      if (sending || stopped()) return;
      sending = send()
        .catch(() => fail("验证通道未能确认操作，请重新扫码。"))
        .finally(() => {
          sending = undefined;
          if (pending.current.length && !stopped()) wake.current();
        });
    };
    async function subscribe() {
      try {
        for await (const event of handoffStream(id, lease, signal)) {
          if (stopped()) return;
          if (event.type === "done") {
            await sending;
            if (!stopped()) done();
            return;
          }
          if (event.type === "hold") {
            deadline.current = 0;
            window.clearTimeout(timer);
            timer = window.setTimeout(() => fail(), 2000);
            setFrame((old) => old && { ...old, controls: [] });
            continue;
          }
          if (event.type === "valid") {
            renew(event.expires);
            continue;
          }
          const data = event.frame;
          if (data.generation !== generation) {
            // Collector 可先推送下一代，待原手势确认后才开放输入。
            await sending;
            if (stopped()) return;
            if ((generation && !released) || data.sequence !== 1) return fail();
            generation = data.generation;
            next.current = 1;
            released = false;
            locked.current = false;
          }
          renew(data.expires_at);
          setFrame(locked.current ? { ...data, controls: [] } : data);
        }
      } catch (error) {
        if (stopped()) return;
        if (isProblemError(error) && error.status === 410) return done();
        fail("验证画面连接中断，请重新扫码。");
      }
    }
    timer = window.setTimeout(() => fail(), 3000);
    void subscribe();
    return () => {
      controller.abort();
      clearCaptureTimer();
      window.clearTimeout(timer);
    };
  }, [id, lease, csrf, stop, done]);
  return (
    <div className="grid min-h-44 place-items-center bg-surface p-3">
      {!frame ? (
        <InlineLoading label="正在读取验证画面" />
      ) : (
        <div
          className="max-w-full touch-none select-none"
          onPointerDownCapture={(e) => handlers().onPointerDown(e)}
          onGotPointerCapture={(e) => {
            if (drag.current?.id === e.pointerId && e.currentTarget.hasPointerCapture(e.pointerId))
              clearCaptureTimer();
          }}
          onPointerMove={(e) => {
            const r = e.currentTarget.getBoundingClientRect();
            const { x, y } = relativePoint(e, r);
            const control = hitControl(frame.controls ?? [], x, y);
            e.currentTarget.style.cursor =
              drag.current?.control?.kind === "slider"
                ? "grabbing"
                : control?.kind === "slider"
                  ? "grab"
                  : control
                    ? "pointer"
                    : "default";
            handlers().onPointerMove(e);
          }}
          onPointerUpCapture={(e) => {
            e.currentTarget.style.cursor = "default";
            handlers().onPointerUp(e);
          }}
          onPointerCancel={(e) => handlers().onPointerCancel(e.pointerId)}
          onLostPointerCapture={recoverCapture}
        >
          <img
            alt="本人操作区域"
            className="pointer-events-none block rounded-xl max-h-[max(200px,calc(100dvh-220px))] w-auto max-w-full"
            draggable={false}
            src={"data:image/png;base64," + frame.png}
            onError={() => terminate("验证画面解码失败，请重新扫码。")}
          />
        </div>
      )}
    </div>
  );
}
