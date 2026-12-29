import { Check, Copy, type LucideIcon } from "lucide-react";
import { useEffect, useState } from "react";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogDescription,
  DialogTitle,
} from "./ui/dialog";
import { cn } from "../lib/utils";

export function CopyValue({
  label,
  description,
  value,
  compact,
  className,
  icon: Icon = Copy,
  showLabel,
  onBlocked,
}: {
  label: string;
  description?: string | undefined;
  value: string | (() => string);
  compact?: boolean;
  className?: string;
  icon?: LucideIcon;
  showLabel?: boolean;
  onBlocked?: ((text: string) => void) | undefined;
}) {
  const [result, setResult] = useState("");
  useEffect(() => {
    if (!compact || !result) return;
    const timeout = window.setTimeout(() => setResult(""), 2000);
    return () => window.clearTimeout(timeout);
  }, [compact, result]);
  async function copy() {
    const text = typeof value === "string" ? value : value();
    try {
      await navigator.clipboard.writeText(text);
      setResult("已复制");
    } catch {
      if (onBlocked) {
        setResult("");
        onBlocked(text);
      } else setResult("请手动复制");
    }
  }
  return (
    <button
      type="button"
      className={cn(
        "inline-flex shrink-0 items-center gap-1 rounded p-1 text-secondary hover:bg-accent-soft hover:text-accent",
        compact &&
          !showLabel &&
          "relative size-8 justify-center rounded-lg text-muted [&_svg]:size-4",
        className,
      )}
      onClick={() => void copy()}
      onBlur={() => setResult("")}
      title={description ? "复制" + label + " · " + description : "复制" + label}
      aria-description={description}
      aria-label={"复制" + label}
    >
      {result === "已复制" ? (
        <Check className="size-3.5 text-success" aria-hidden />
      ) : (
        <Icon className="size-3.5" aria-hidden />
      )}
      {showLabel && (
        <span>
          {compact && result === "已复制" ? result : "复制"}
          {label}
        </span>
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
        {compact && result === "已复制" ? result + label : result}
      </span>
    </button>
  );
}

export function ManualCopy({ text, close }: { text: string | null; close: () => void }) {
  if (text === null) return null;
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <DialogContent variant="confirm">
        <DialogHeader>
          <DialogTitle icon={Copy}>手动复制</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>浏览器无法直接写入剪贴板，请复制下方文字。</DialogDescription>
          <textarea
            aria-label="待复制内容"
            readOnly
            className="mt-3 h-32 w-full rounded-lg border border-border bg-surface p-3 text-sm"
            ref={(el) => el?.select()}
            value={text}
          />
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
