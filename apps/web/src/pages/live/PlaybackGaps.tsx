import { ClockAlert } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { ApiSchemas } from "../../api/client";
import { gapDescription, gapDuration, gapLabel, offset } from "./playbackTime";

export function PlaybackGaps({
  gaps,
  onGap,
}: {
  gaps: ApiSchemas["PlaybackSpan"][];
  onGap: (ms: number) => void;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const label = `${gaps.length} 处录像缺口`;

  useEffect(() => {
    if (!open) return;
    const dismiss = (event: Event) => {
      if (event.target instanceof Node && !root.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
    };
  }, [open]);

  return (
    <div
      ref={root}
      onKeyDown={(event) => {
        if (open && event.key === "Escape") {
          event.stopPropagation();
          setOpen(false);
          trigger.current?.focus();
        }
      }}
    >
      <button
        ref={trigger}
        type="button"
        aria-label={label}
        title={label}
        aria-expanded={open}
        aria-controls={id}
        className="grid size-8 place-items-center rounded-md text-orange-300 hover:bg-white/20 aria-expanded:bg-white/20"
        onClick={() => setOpen(!open)}
      >
        <ClockAlert aria-hidden className="size-[19px]" />
      </button>
      <ul
        id={id}
        hidden={!open}
        aria-label="录像缺口明细"
        className="app-scrollbar absolute right-2 bottom-full z-30 max-h-40 w-80 max-w-[calc(100%-1rem)] overflow-y-auto rounded-lg border border-white/15 bg-zinc-950/95 p-1 text-xs shadow-lg @md:right-4"
      >
        {open &&
          gaps.map((gap) => (
            <li key={gap.start_ms}>
              <button
                type="button"
                className="grid min-h-11 w-full grid-cols-[1fr_auto] gap-1 rounded-md px-2 py-1.5 text-left hover:bg-white/15 focus-visible:-outline-offset-2"
                aria-label={"定位至" + gapDescription(gap)}
                onClick={() => {
                  setOpen(false);
                  onGap(gap.start_ms);
                }}
              >
                <span className="font-medium text-orange-300">{gapLabel(gap)}</span>
                <span>
                  {gap.gap_precision === "WALL_CLOCK_ESTIMATE" && gap.end_ms !== null && "约 "}
                  {gapDuration(gap)}
                </span>
                <span className="col-span-2 text-zinc-300">
                  {offset(gap.start_ms, true)}
                  {gap.end_ms === null ? " 起" : " – " + offset(gap.end_ms, true)}
                </span>
              </button>
            </li>
          ))}
      </ul>
    </div>
  );
}
