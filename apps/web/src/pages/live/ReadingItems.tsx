import { AudioLines } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { CopyValue } from "../../components/CopyValue";
import { cn } from "../../lib/utils";
import { offset } from "./playbackTime";

type Segment = ApiSchemas["TranscriptSegment"];
type Topic = ApiSchemas["TimelineEntry"];
type Seek = ((ms: number) => void) | undefined;

const showOnHover =
  "[@media(hover:hover)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100";

function ReadingTime({
  item,
  onSeek,
  topic = false,
}: {
  item: Segment | Topic;
  onSeek: Seek;
  topic?: boolean;
}) {
  const { start_ms: start, end_ms: end } = item;
  if (start === null) return <span className="text-xs leading-6 text-muted">时间未知</span>;
  const time = offset(start).replace(/^00:/, "");
  const range = offset(start, true) + (end === null ? "" : " – " + offset(end, true));
  const style = "whitespace-nowrap text-[13px] leading-6 tabular-nums";
  return onSeek ? (
    <button
      type="button"
      title={`定位录像 · ${range}`}
      aria-label={`${topic ? "定位主题录像" : "定位录像"} ${offset(start)}`}
      onClick={() => onSeek(start)}
      className={cn(
        style,
        "rounded underline-offset-4 hover:text-accent hover:underline focus-visible:underline",
        topic ? "text-blue-900 underline dark:text-blue-300" : "text-muted",
      )}
    >
      {time}
    </button>
  ) : (
    <span title={range} className={cn(style, "text-muted")}>
      {time}
    </span>
  );
}

function highlight(text: string, keyword: string, selected: boolean) {
  if (!keyword) return text;
  const escaped = keyword.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return text.split(new RegExp(`(${escaped})`, "iu")).map((part, index) =>
    index % 2 === 1 ? (
      <mark
        key={index}
        className={cn(
          "inline-block max-w-full rounded-sm bg-accent/10 align-top [overflow-wrap:anywhere] text-accent-hover",
          selected && "bg-accent text-accent-foreground",
        )}
      >
        {part}
      </mark>
    ) : (
      part
    ),
  );
}

export function TranscriptRow({
  line,
  current,
  playing,
  keyword,
  onSeek,
  ref,
}: {
  line: Segment;
  current: boolean;
  playing: boolean;
  keyword: string;
  onSeek: Seek;
  ref: React.Ref<HTMLElement>;
}) {
  return (
    <article
      ref={ref}
      data-segment-id={line.id}
      aria-current={current || (playing && "time")}
      className="group px-1 py-2"
    >
      <div className="mb-1 flex items-center gap-2 text-[13px] leading-6 text-muted">
        <span
          aria-hidden
          className="grid size-5 place-items-center rounded-full bg-accent text-accent-foreground"
        >
          <AudioLines className="size-3.5" />
        </span>
        说话人
        <ReadingTime item={line} onSeek={onSeek} />
        <CopyValue
          compact
          className={cn("-my-1 -mr-1 ml-auto", showOnHover)}
          label="本段逐字稿"
          value={line.text}
        />
      </div>
      <p className="whitespace-pre-wrap break-words text-[15px] leading-6 text-zinc-700 dark:text-zinc-200">
        <span
          className={cn(
            !keyword &&
              (current || playing) &&
              "box-decoration-clone rounded-sm bg-sky-100 text-blue-950 dark:bg-accent-soft dark:text-blue-200",
          )}
        >
          {highlight(line.text, keyword, current)}
        </span>
      </p>
    </article>
  );
}

export function TimelineRow({
  topic,
  selected,
  playing,
  onSeek,
  onLocate,
}: {
  topic: Topic;
  selected: boolean;
  playing: boolean;
  onSeek: Seek;
  onLocate: () => void;
}) {
  return (
    <div
      className={cn(
        "group relative grid grid-cols-[auto_minmax(0,1fr)] items-start gap-x-2.5 rounded-xl px-2.5 py-2 text-zinc-700 hover:bg-surface-muted dark:text-zinc-300",
        (selected || playing) &&
          "bg-sky-100 text-blue-950 hover:bg-sky-100 dark:bg-accent-soft dark:text-blue-200 dark:hover:bg-accent-soft",
      )}
    >
      <ReadingTime item={topic} onSeek={onSeek} topic />
      <button
        type="button"
        aria-pressed={selected}
        aria-current={playing ? "time" : undefined}
        className="rounded text-left text-[15px] leading-6 break-words before:float-right before:h-6 before:w-7"
        title="定位逐字稿引用"
        onClick={onLocate}
      >
        <strong className={cn("mr-1.5 font-semibold", !selected && !playing && "text-ink")}>
          {topic.heading}
        </strong>
        {topic.summary}
      </button>
      <CopyValue
        compact
        className={cn("absolute top-1 right-1", showOnHover)}
        label="主题和摘要"
        value={topic.heading + "\n" + topic.summary}
      />
    </div>
  );
}
