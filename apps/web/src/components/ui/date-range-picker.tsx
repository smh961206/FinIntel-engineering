import { ArrowRight, CalendarDays, ChevronDown, X } from "lucide-react";
import { lazy, Suspense, useState } from "react";
import { cn } from "../../lib/utils";
import { Button } from "./button";
import { Popover, PopoverContent, PopoverTrigger } from "./popover";
import { InlineLoading } from "./skeleton";

const DateRangeEditor = lazy(() => import("./date-range-editor"));

/** 北京时间的自然日，YYYY-MM-DD。空字符串表示该端不限。 */
type DateRange = { from: string; to: string };
export type DateRangePickerProps = {
  value: DateRange;
  onChange: (value: DateRange) => void;
  label?: string;
};

export function DateRangePicker({ value, onChange, label = "日期范围筛选" }: DateRangePickerProps) {
  const [open, setOpen] = useState(false);
  const hasDate = !!(value.from || value.to);
  return (
    <div className="flex max-w-full min-w-0 items-center gap-1">
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button
            type="button"
            className={cn(
              "min-w-0 shrink gap-1.5 whitespace-nowrap px-2 text-xs @sm:gap-2 @sm:px-2.5 font-normal tabular-nums data-[state=open]:border-accent/60 data-[state=open]:ring-2 data-[state=open]:ring-accent/15",
              !hasDate && "text-secondary",
            )}
          >
            <span className="sr-only">{label}</span>
            <CalendarDays aria-hidden className="text-muted" />
            {value.from || "开始日期"}
            <ArrowRight aria-hidden className="text-muted" />
            {value.to || "结束日期"}
            <ChevronDown aria-hidden className="text-muted" />
          </Button>
        </PopoverTrigger>
        <PopoverContent
          align="end"
          aria-label={label}
          className="w-[300px] p-0"
          onOpenAutoFocus={(event) => event.preventDefault()}
        >
          <Suspense fallback={<InlineLoading className="p-4" label="正在加载日历" />}>
            <DateRangeEditor
              value={value}
              onChange={(next) => {
                onChange(next);
                setOpen(false);
              }}
            />
          </Suspense>
        </PopoverContent>
      </Popover>
      {hasDate && (
        <Button
          type="button"
          size="iconCompact"
          variant="ghost"
          aria-label="清空日期范围"
          onClick={() => onChange({ from: "", to: "" })}
        >
          <X aria-hidden />
        </Button>
      )}
    </div>
  );
}
