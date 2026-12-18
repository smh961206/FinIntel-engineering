import type { PointerEvent, RefObject } from "react";
import type { ApiSchemas } from "../api/client";

type Input = ApiSchemas["HandoffPointer"];
type Control = ApiSchemas["HandoffControl"];
export type Drag = { id: number; rect: DOMRect; control?: Control | undefined };
export function hitControl(controls: Control[], x: number, y: number) {
  return controls.find((c) => c.left <= x && x < c.right && c.top <= y && y < c.bottom);
}

export function relativePoint(e: PointerEvent<HTMLElement>, rect: DOMRect) {
  return {
    x: ((e.clientX - rect.left) * 320) / rect.width,
    y: ((e.clientY - rect.top) * 96) / rect.height,
  };
}

type Props = {
  controls?: Control[];
  generation: string | undefined;
  pending: RefObject<Input[]>;
  next: RefObject<number>;
  drag: RefObject<Drag | null>;
  deadline: RefObject<number>;
  stop: (reason?: string) => void;
  wake?: () => void;
  stopped: () => boolean;
  released: () => void;
};
export function pointerHandlers({
  controls,
  generation,
  pending,
  next,
  drag,
  deadline,
  stop,
  wake,
  stopped,
  released,
}: Props) {
  function send(e: PointerEvent<HTMLElement>, phase: Input["phase"]) {
    if (!generation || stopped() || !e.isTrusted || !e.isPrimary) return;
    if (drag.current && drag.current.id !== e.pointerId) return;
    if (phase !== "down" && !drag.current) return;
    if (Date.now() >= deadline.current) {
      if (drag.current) stop("拖动期间验证画面已过期，请重新扫码。");
      return;
    }
    const r = e.currentTarget.getBoundingClientRect();
    const { x, y } = relativePoint(e, r);
    if (phase === "down") {
      const control = controls && hitControl(controls, x, y);
      if (controls && !control) return;
      if (drag.current || e.button !== 0 || e.buttons !== 1) return;
      drag.current = { id: e.pointerId, rect: r, control };
      e.currentTarget.setPointerCapture(e.pointerId);
    }
    if (!drag.current) return;
    const { rect, control } = drag.current;
    if (control && control.kind !== "slider") {
      if (phase === "move") return;
      if (!hitControl([control], x, y)) return stop("松手位置已离开验证按钮，请重新扫码。");
    }
    if (r.width !== rect.width || r.height !== rect.height || r.x !== rect.x || r.y !== rect.y)
      return stop("拖动时验证区域的位置发生变化，请重新扫码。");
    if (phase === "move" && e.buttons !== 1) return;
    if (phase === "up" && e.button !== 0) return stop("未确认主指针松手，请重新扫码。");
    if (x < 0 || x >= 320 || y < 0 || y >= 96) {
      if (phase === "move" && control?.kind === "slider") return;
      return stop("松手位置超出验证区域，请重新扫码。");
    }
    const queue = pending.current;
    if (phase === "move" && queue.at(-1)?.phase === "move") {
      queue.pop();
      next.current--;
    }
    if (next.current > 512 || queue.length >= 3) return stop("本次拖动超过输入限制，请重新扫码。");
    queue.push({
      generation,
      phase,
      sequence: next.current++,
      ...(controls ? { precise: true, x, y } : { x: Math.floor(x), y: Math.floor(y) }),
    });
    if (phase === "up") {
      drag.current = null;
      released();
    }
    wake?.();
  }
  return {
    onPointerDown: (e: PointerEvent<HTMLElement>) => send(e, "down"),
    onPointerMove: (e: PointerEvent<HTMLElement>) => send(e, "move"),
    onPointerUp: (e: PointerEvent<HTMLElement>) => send(e, "up"),
    onPointerCancel: (id = drag.current?.id) => {
      if (drag.current && drag.current.id === id) stop("浏览器取消了本次拖动，请重新扫码。");
    },
    onLostPointerCapture: (id = drag.current?.id) => {
      if (drag.current && drag.current.id === id) stop("验证区丢失了指针控制，请重新扫码。");
    },
  };
}
