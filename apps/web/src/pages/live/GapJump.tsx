import { useRef, type RefObject } from "react";
import { ClockAlert } from "lucide-react";

export function GapJump({
  panel,
  count,
  name,
  pause,
}: {
  panel: RefObject<HTMLDivElement | null>;
  count: number;
  name: string;
  pause: () => void;
}) {
  const previous = useRef<HTMLElement | null>(null);
  return (
    <button
      type="button"
      className="ml-auto inline-flex items-center gap-1 rounded-md bg-warning/10 px-2 py-1 text-xs font-medium text-warning hover:bg-warning/20"
      aria-label={String(count) + " 处" + name + "缺口"}
      title={"定位下一处" + name + "缺口"}
      onClick={() => {
        if (!panel.current) return;
        const nodes = Array.from(panel.current.querySelectorAll<HTMLElement>("[data-gap]"));
        const index = previous.current ? nodes.indexOf(previous.current) : -1;
        const next = nodes[index + 1] ?? nodes[0];
        if (!next) return;
        pause();
        previous.current = next;
        next.focus({ preventScroll: true });
        next.scrollIntoView({ block: "nearest" });
      }}
    >
      <ClockAlert aria-hidden className="size-3.5" />
      {count} 处缺口
    </button>
  );
}
