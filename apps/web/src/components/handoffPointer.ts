import type { PointerEvent, RefObject } from "react";
import type { ApiSchemas } from "../api/client";

type Input = ApiSchemas["HandoffPointer"];
type Props = {
  generation: string | undefined;
  pending: RefObject<Input[]>;
  next: RefObject<number>;
  drag: RefObject<{ id: number; rect: DOMRect } | null>;
  deadline: RefObject<number>;
  stop: () => void;
  stopped: () => boolean;
  released: () => void;
};
export function pointerHandlers({
  generation,
  pending,
  next,
  drag,
  deadline,
  stop,
  stopped,
  released,
}: Props) {
  function send(e: PointerEvent<HTMLImageElement>, phase: Input["phase"]) {
    if (!generation || stopped()) return;
    if (Date.now() >= deadline.current) return stop();
    const r = e.currentTarget.getBoundingClientRect();
    if (phase === "down") {
      if (drag.current || !e.isTrusted || !e.isPrimary || e.button !== 0) return stop();
      drag.current = { id: e.pointerId, rect: r };
      e.currentTarget.setPointerCapture(e.pointerId);
    }
    if (!drag.current) return;
    const { id, rect } = drag.current;
    if (
      !e.isTrusted ||
      !e.isPrimary ||
      e.pointerId !== id ||
      (phase === "up" ? e.button !== 0 : e.buttons !== 1) ||
      r.width !== rect.width ||
      r.height !== rect.height ||
      r.x !== rect.x ||
      r.y !== rect.y ||
      e.clientX < r.left ||
      e.clientX >= r.right ||
      e.clientY < r.top ||
      e.clientY >= r.bottom
    )
      return stop();
    const queue = pending.current;
    if (phase === "move" && queue.at(-1)?.phase === "move") {
      queue.pop();
      next.current--;
    }
    if (next.current > 512 || queue.length >= 3) return stop();
    queue.push({
      generation,
      phase,
      sequence: next.current++,
      x: Math.floor(((e.clientX - r.left) * 320) / r.width),
      y: Math.floor(((e.clientY - r.top) * 96) / r.height),
    });
    if (phase === "up") {
      drag.current = null;
      released();
    }
  }
  return {
    onPointerDown: (e: PointerEvent<HTMLImageElement>) => send(e, "down"),
    onPointerMove: (e: PointerEvent<HTMLImageElement>) => send(e, "move"),
    onPointerUp: (e: PointerEvent<HTMLImageElement>) => send(e, "up"),
    onPointerCancel: stop,
    onLostPointerCapture: () => {
      if (drag.current) stop();
    },
  };
}
