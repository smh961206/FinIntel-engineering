import { isComposingKey } from "../../lib/isComposingKey";
import { Search, X } from "lucide-react";
import { useRef, useState } from "react";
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
  // 组词阶段只更新输入框，拼音和候选词不改变搜索范围、页码与已保存的查询。
  const [preedit, setPreedit] = useState<string | null>(null);
  function clear() {
    setPreedit(null);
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
        value={preedit ?? value}
        className="px-9 pointer-coarse:h-11 pointer-coarse:pr-12 [&::-webkit-search-cancel-button]:hidden"
        onCompositionStart={(e) => setPreedit(e.currentTarget.value)}
        onCompositionEnd={(e) => {
          setPreedit(null);
          if (e.currentTarget.value !== value) onChange(e.currentTarget.value);
        }}
        onChange={(e) => {
          const next = e.currentTarget.value;
          if (preedit !== null) setPreedit(next);
          else if (next !== value) onChange(next);
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape" && value && preedit === null && !isComposingKey(e.nativeEvent)) {
            e.preventDefault();
            e.stopPropagation();
            clear();
          }
        }}
      />
      {(preedit ?? value) && (
        <Button
          type="button"
          size="iconCompact"
          variant="ghost"
          aria-label={clearLabel}
          className="absolute right-0.5 top-1/2 -translate-y-1/2 pointer-coarse:right-0 pointer-coarse:size-11"
          onClick={clear}
        >
          <X aria-hidden />
        </Button>
      )}
    </div>
  );
}
