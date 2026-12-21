import { Ellipsis } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "../components/ui/button";

export function TaskMore({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    function outside(event: Event) {
      const target = event.target;
      if (
        target instanceof Node &&
        !root.current?.contains(target) &&
        !document.querySelector('[role="dialog"]')
      )
        setOpen(false);
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [open]);
  return (
    <div
      ref={root}
      className="relative"
      onKeyDown={(event) => {
        if (event.key === "Escape" && root.current?.contains(event.target as Node)) {
          setOpen(false);
          trigger.current?.focus();
        }
      }}
    >
      <Button
        ref={trigger}
        size="icon"
        aria-label="更多操作"
        title="更多操作"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <Ellipsis aria-hidden />
      </Button>
      {open && (
        <div className="absolute top-full right-0 z-20 mt-1 min-w-32 rounded-lg border border-border bg-surface p-1 shadow-md [&_button]:w-full [&_button]:justify-start [&_button]:border-0 [&_button]:px-3 [&_button_span]:not-sr-only">
          {children}
        </div>
      )}
    </div>
  );
}
