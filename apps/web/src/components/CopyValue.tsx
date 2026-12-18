import { Check, Copy } from "lucide-react";
import { useEffect, useState } from "react";
import { cn } from "../lib/utils";

export function CopyValue({
  label,
  value,
  compact,
  className,
}: {
  label: string;
  value: string | (() => string);
  compact?: boolean;
  className?: string;
}) {
  const [result, setResult] = useState("");
  useEffect(() => {
    if (!compact || !result) return;
    const timeout = window.setTimeout(() => setResult(""), 2000);
    return () => window.clearTimeout(timeout);
  }, [compact, result]);
  async function copy() {
    try {
      await navigator.clipboard.writeText(typeof value === "string" ? value : value());
      setResult("已复制");
    } catch {
      setResult("请手动复制");
    }
  }
  return (
    <button
      type="button"
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded p-1 text-secondary hover:bg-accent-soft hover:text-accent",
        compact && "relative size-8 justify-center rounded-lg text-muted [&_svg]:size-4",
        className,
      )}
      onClick={() => void copy()}
      onBlur={() => setResult("")}
      title={"复制" + label}
      aria-label={"复制" + label}
    >
      {result === "已复制" ? (
        <Check className="size-3.5 text-success" aria-hidden />
      ) : (
        <Copy className="size-3.5" aria-hidden />
      )}
      <span
        role="status"
        className={cn(
          "text-xs empty:hidden",
          compact &&
            (result === "已复制"
              ? "sr-only"
              : "absolute right-full z-10 whitespace-nowrap rounded bg-surface px-2 py-1 text-secondary shadow-sm ring-1 ring-border"),
        )}
      >
        {result}
      </span>
    </button>
  );
}
