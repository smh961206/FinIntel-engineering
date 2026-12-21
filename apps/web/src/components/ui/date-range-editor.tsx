import { format } from "date-fns";
import { useState } from "react";
import { TZDate } from "react-day-picker";
import { cn } from "../../lib/utils";
import { Button } from "./button";
import { Calendar } from "./calendar";
import type { DateRangePickerProps } from "./date-range-picker";
import { Input } from "./input";

const datePattern = "yyyy-MM-dd";

function parseDay(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return undefined;
  const date = new TZDate(value + "T00:00:00+08:00", "Asia/Shanghai");
  return Number.isFinite(date.getTime()) && format(date, datePattern) === value ? date : undefined;
}

export default function DateRangeEditor({ value, onChange }: DateRangePickerProps) {
  const [draft, setDraft] = useState(value);
  const [active, setActive] = useState<keyof typeof value>(value.from && !value.to ? "to" : "from");
  const from = parseDay(draft.from);
  const to = parseDay(draft.to);
  const [month, setMonth] = useState<Date>(() => from ?? to ?? TZDate.tz("Asia/Shanghai"));
  const dates = { from, to };
  const invalid = (draft.from && !from) || (draft.to && !to);
  const reversed = from && to && from > to;
  const error = invalid ? "请按 YYYY-MM-DD 输入有效日期" : reversed ? "开始日期晚于结束日期" : "";

  function select(day: Date) {
    setDraft({ ...draft, [active]: format(day, datePattern) });
    setMonth(day);
    setActive(active === "from" ? "to" : "from");
  }

  return (
    <form
      className="flex max-h-[calc(var(--radix-popover-content-available-height)-2px)] flex-col"
      onSubmit={(event) => {
        event.preventDefault();
        if (!error) onChange(draft);
      }}
    >
      <div className="app-scrollbar min-h-0 overflow-y-auto overscroll-contain">
        <div className="flex items-end gap-2 px-3 pt-3">
          {(["from", "to"] as const).map((key) => (
            <label key={key} className="grid min-w-0 flex-1 gap-1.5 text-xs text-secondary">
              {key === "from" ? "开始日期" : "结束日期"}
              <Input
                className={cn(
                  "h-8 px-2 text-center text-sm tabular-nums",
                  active === key && "border-accent/60 bg-accent/5",
                )}
                placeholder="不限"
                maxLength={10}
                value={draft[key]}
                aria-invalid={!!reversed || (!!draft[key] && !dates[key])}
                onFocus={(event) => {
                  setActive(key);
                  const day = dates[key];
                  if (day) setMonth(day);
                  event.target.select();
                }}
                onChange={(event) => {
                  const text = event.target.value;
                  setDraft({ ...draft, [key]: text });
                  const day = parseDay(text);
                  if (day) setMonth(day);
                }}
              />
            </label>
          ))}
        </div>
        {error && (
          <p role="alert" className="px-3 pt-2 text-xs text-danger">
            {error}
          </p>
        )}
        <div className="p-3 [@media(max-height:700px)]:py-2">
          <Calendar
            autoFocus
            mode="range"
            month={month}
            onMonthChange={setMonth}
            selected={reversed ? undefined : dates}
            onSelect={(_, day) => select(day)}
          />
        </div>
      </div>
      <div className="flex shrink-0 gap-1 border-t border-border bg-surface p-2">
        <Button
          type="button"
          size="compact"
          variant="ghost"
          onClick={() => select(TZDate.tz("Asia/Shanghai"))}
        >
          今天
        </Button>
        <Button
          type="button"
          size="compact"
          variant="ghost"
          onClick={() => {
            setDraft({ from: "", to: "" });
            setActive("from");
          }}
        >
          清空
        </Button>
        <Button
          className="ml-auto"
          size="compact"
          variant="primary"
          type="submit"
          disabled={!!error}
        >
          应用
        </Button>
      </div>
    </form>
  );
}
