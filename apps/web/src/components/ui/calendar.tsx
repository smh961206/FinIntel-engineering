import { format } from "date-fns";
import { zhCN } from "date-fns/locale/zh-CN";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { DayPicker, type DayPickerProps } from "react-day-picker";
import { cn } from "../../lib/utils";
import { buttonVariants } from "./button";

const monthButton = buttonVariants({ variant: "ghost", size: "iconCompact" });

export function Calendar({ classNames, className, labels, components, ...props }: DayPickerProps) {
  return (
    <DayPicker
      data-slot="calendar"
      locale={zhCN}
      lang="zh-CN"
      timeZone="Asia/Shanghai"
      showOutsideDays
      className={cn("relative text-sm tabular-nums", className)}
      classNames={{
        nav: "absolute inset-x-0 top-0 flex items-center justify-between",
        button_previous: monthButton,
        button_next: monthButton,
        month_caption: "flex h-8 items-center justify-center font-semibold",
        month_grid: "mt-1 w-full table-fixed border-collapse text-center",
        weekday: "h-8 text-xs font-normal text-muted",
        day: "h-9 p-0 [@media(max-height:700px)]:h-8",
        day_button: cn(
          buttonVariants({ variant: "ghost", size: "icon" }),
          "size-full rounded-md border-0 text-inherit transition-none focus-visible:relative focus-visible:z-10",
        ),
        outside: "text-muted/70",
        today: "[&>button]:ring-1 [&>button]:ring-accent/60 [&>button]:ring-inset",
        selected:
          "[&:not(.range-middle)>button]:bg-accent [&:not(.range-middle)>button]:text-accent-foreground",
        range_middle: "range-middle bg-accent/10 text-accent [&>button:hover]:bg-accent/10",
        range_start: "rounded-l-md bg-accent/10",
        range_end: "rounded-r-md bg-accent/10",
        ...classNames,
      }}
      labels={{
        labelNav: () => "切换月份",
        labelNext: () => "下个月",
        labelPrevious: () => "上个月",
        labelDayButton: (day, modifiers) =>
          format(day, "yyyy年M月d日 EEEE", { locale: zhCN }) +
          (modifiers.today ? "，今天" : "") +
          (modifiers.selected ? "，已选" : ""),
        ...labels,
      }}
      components={{
        Chevron: ({ orientation }) => {
          const Icon = orientation === "left" ? ChevronLeft : ChevronRight;
          return <Icon aria-hidden />;
        },
        ...components,
      }}
      {...props}
    />
  );
}
