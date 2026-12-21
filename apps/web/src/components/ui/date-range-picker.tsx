import { ArrowRight, CalendarDays, ChevronDown, X } from "lucide-react";
import { lazy, Suspense, useState } from "react";
import { cn } from "../../lib/utils";
import { Dialog, DialogTrigger, DialogContent, DialogHeader, DialogTitle } from "./dialog";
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
  modal?: boolean;
};

export function DateRangePicker({
  value,
  onChange,
  label = "日期范围筛选",
  modal = false,
}: DateRangePickerProps) {
  const [open, setOpen] = useState(false);
  const hasDate = !!(value.from || value.to);
  // 弹窗内沿用同一套焦点管理，避免外层对话框把焦点从日期输入框抢走。
  const Root = modal ? Dialog : Popover;
  const Trigger = modal ? DialogTrigger : PopoverTrigger;
  const editor = (
    <Suspense fallback={<InlineLoading className="p-4" label="正在加载日历" />}>
      <DateRangeEditor
        value={value}
        onChange={(next) => {
          onChange(next);
          setOpen(false);
        }}
      />
    </Suspense>
  );
  return (
    <div className="flex max-w-full min-w-0 items-center gap-1">
      <Root open={open} onOpenChange={setOpen}>
        <Trigger asChild>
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
        </Trigger>
        {modal ? (
          <DialogContent className="w-[320px] [&_form]:min-h-0" aria-describedby={undefined}>
            <DialogHeader>
              <DialogTitle icon={CalendarDays} className="text-sm">
                {label}
              </DialogTitle>
            </DialogHeader>
            {editor}
          </DialogContent>
        ) : (
          <PopoverContent
            align="end"
            aria-label={label}
            className="w-[300px] p-0"
            onOpenAutoFocus={(event) => event.preventDefault()}
          >
            {editor}
          </PopoverContent>
        )}
      </Root>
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
