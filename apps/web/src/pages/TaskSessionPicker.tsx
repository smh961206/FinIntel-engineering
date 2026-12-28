import { RadioTower } from "lucide-react";
import { useState } from "react";
import { Button } from "../components/ui/button";
import { DateRangePicker } from "../components/ui/date-range-picker";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { SearchInput } from "../components/ui/search-input";
import { ReadFailure } from "../components/ReadFailure";
import { PlatformLogo } from "../components/PlatformLogo";
import { useDebouncedValue } from "../lib/useDebouncedValue";
import { platform } from "./creatorConfig";
import { overviewRange } from "./live/overviewRange";
import { sessionTimes } from "./live/sessionPresentation";
import { liveTitle } from "./live/sessionTitle";
import { readSessionFilter } from "./live/sessionTasks";
import { liveSessionRows, useLiveSessions } from "./useLiveSessions";
import type { TaskFilters } from "./taskFilters";

type Props = {
  selected: string;
  site: TaskFilters["platform"];
  onPick: (id: string) => void;
};

export function TaskSessionPicker(props: Props) {
  const [open, setOpen] = useState(false);
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button size="compact" variant="ghost" className="text-accent pointer-coarse:min-h-11">
          <RadioTower aria-hidden />
          {props.selected ? "切换场次" : "选择直播"}
        </Button>
      </DialogTrigger>
      {open && (
        <SessionChoices
          {...props}
          onPick={(id) => {
            setOpen(false);
            props.onPick(id);
          }}
        />
      )}
    </Dialog>
  );
}

function SessionChoices({ selected, site, onPick }: Props) {
  const [text, setText] = useState("");
  const [dates, setDates] = useState({ from: "", to: "" });
  const q = useDebouncedValue(text.trim(), 220);
  const range = overviewRange(site ?? "all", dates.from, dates.to);
  const list = useLiveSessions({ ...range?.query, ...(q && { q }) }, { enabled: !!range });
  // 关键词变化后不能选择上一轮的占位数据。续页失败时仍可使用已确认的页。
  const pending = q !== text.trim() || list.isPending || list.isPlaceholderData;
  const data = list.data;
  const rows = liveSessionRows(data?.pages ?? []);
  const cursor = data?.pages.at(-1)?.next_cursor;
  const repeated = !!cursor && data.pageParams.includes(cursor);
  return (
    <DialogContent variant="search">
      <DialogHeader>
        <DialogTitle icon={RadioTower}>选择直播场次</DialogTitle>
        <DialogDescription>
          {site ? platform[site] + " · " : ""}按发现日期筛选（北京时间），保留当前任务筛选条件。
        </DialogDescription>
      </DialogHeader>
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
        <div className="min-w-0 flex-1 basis-52">
          <SearchInput
            label="搜索直播场次"
            placeholder="博主、直播标题或平台"
            maxLength={200}
            value={text}
            onChange={setText}
          />
        </div>
        <DateRangePicker modal label="选择直播发现日期" value={dates} onChange={setDates} />
      </div>
      <DialogBody className="space-y-2">
        {selected && (
          <Button size="compact" variant="ghost" onClick={() => onPick("")}>
            全部场次
          </Button>
        )}
        {!range ? (
          <p role="alert">请核对直播发现日期。</p>
        ) : pending ? (
          <p role="status">正在查询直播场次…</p>
        ) : list.isError && !list.isFetchNextPageError ? (
          <ReadFailure
            name="直播场次"
            retry={() => void list.refetch()}
            retrying={list.isFetching}
          />
        ) : (
          <>
            <div className="divide-y divide-border">
              {rows.map((row) => {
                const times = sessionTimes(row);
                const creator = row.creator_name?.trim() || row.platform_nickname || "博主未获取";
                return (
                  <button
                    type="button"
                    key={row.id}
                    disabled={!readSessionFilter(row.id)}
                    aria-pressed={row.id === selected}
                    onClick={() => onPick(row.id)}
                    className="grid w-full gap-1 rounded-md px-2 py-3 text-left text-sm hover:bg-surface-muted focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent aria-pressed:bg-accent-soft"
                  >
                    <span className="break-words font-medium text-ink">{liveTitle(row)}</span>
                    <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-secondary">
                      <PlatformLogo platform={row.platform} compact />
                      <span>{platform[row.platform]}</span>
                      <span className="min-w-0 break-all">{creator}</span>
                      <time dateTime={times.time}>
                        {times.startKind} {times.start}
                      </time>
                      <span className="font-mono">#{row.id.slice(0, 8)}</span>
                      {row.id === selected && <span className="text-accent">已选</span>}
                    </span>
                  </button>
                );
              })}
            </div>
            {!rows.length && !cursor && <p role="status">没有匹配的直播，请调整关键词或日期。</p>}
            {repeated ? (
              <ReadFailure
                name="后续场次"
                message="分页位置重复，未能读取全部场次"
                retry={() => void list.refetch()}
              />
            ) : list.isFetchNextPageError ? (
              <ReadFailure
                name="后续场次"
                retry={() => void list.fetchNextPage()}
                retrying={list.isFetching}
              />
            ) : list.hasNextPage ? (
              <Button
                variant="ghost"
                disabled={list.isFetching}
                onClick={() => void list.fetchNextPage()}
              >
                {list.isFetchingNextPage ? "正在加载…" : "加载更多场次"}
              </Button>
            ) : null}
          </>
        )}
      </DialogBody>
    </DialogContent>
  );
}
