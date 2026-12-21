import { cn } from "../../lib/utils";

export function SwitchTrack({ checked }: { checked: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "order-last inline-flex h-5 w-9 shrink-0 items-center rounded-full p-0.5 transition-colors peer-focus-visible:ring-2 peer-focus-visible:ring-accent peer-focus-visible:ring-offset-2",
        checked ? "bg-accent" : "bg-muted/50",
      )}
    >
      <span
        className={cn(
          "size-4 rounded-full bg-white shadow-sm transition-transform",
          checked && "translate-x-4",
        )}
      />
    </span>
  );
}

export function Switch({
  label,
  checked,
  disabled,
  onChange,
  children,
  className,
}: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (value: boolean) => void;
  children?: React.ReactNode;
  className?: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-label={label}
      aria-checked={checked}
      disabled={disabled}
      className={cn(
        "inline-flex min-h-9 shrink-0 items-center justify-center gap-2 rounded-md disabled:cursor-not-allowed disabled:opacity-50",
        className,
      )}
      onClick={() => onChange(!checked)}
    >
      {children}
      <SwitchTrack checked={checked} />
    </button>
  );
}
