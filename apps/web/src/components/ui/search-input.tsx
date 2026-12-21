import { Search, X } from "lucide-react";
import { useRef } from "react";
import { Button } from "./button";
import { Input } from "./input";

export function SearchInput({
  value,
  onChange,
  label,
  clearLabel = "清空搜索",
  ...props
}: {
  value: string;
  onChange: (value: string) => void;
  label: string;
  clearLabel?: string;
  placeholder: string;
  title?: string;
  maxLength?: number;
  autoFocus?: boolean;
  type?: "search";
}) {
  const ref = useRef<HTMLInputElement>(null);
  function clear() {
    onChange("");
    ref.current?.focus();
  }
  return (
    <div className="relative min-w-0 flex-1">
      <Search
        aria-hidden
        className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted"
      />
      <Input
        {...props}
        ref={ref}
        data-search-field=""
        aria-label={label}
        value={value}
        className="px-9 [&::-webkit-search-cancel-button]:hidden"
        onChange={(e) => onChange(e.currentTarget.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape" && value && !e.nativeEvent.isComposing) {
            e.preventDefault();
            e.stopPropagation();
            clear();
          }
        }}
      />
      {value && (
        <Button
          type="button"
          size="iconCompact"
          variant="ghost"
          aria-label={clearLabel}
          className="absolute right-0.5 top-1/2 -translate-y-1/2"
          onClick={clear}
        >
          <X aria-hidden />
        </Button>
      )}
    </div>
  );
}
