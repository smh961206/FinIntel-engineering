import { AudioLines, ClipboardClock, Ellipsis } from "lucide-react";
import { memo, useRef, useState } from "react";
import type { ApiSchemas } from "../../api/client";
import { CopyValue } from "../../components/CopyValue";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "../../components/ui/dialog";
import { cn } from "../../lib/utils";
import { offset } from "./playbackTime";

type Segment = ApiSchemas["TranscriptSegment"];
type Topic = ApiSchemas["TimelineEntry"];
type Seek = ((ms: number) => void) | undefined;

const showOnHover =
  "[@media(hover:hover)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100";

function selectManualText(node: HTMLTextAreaElement | null) {
  node?.focus();
  node?.select();
}

export function TranscriptCopy({
  lines,
  label,
  className,
}: {
  lines: readonly Segment[];
  label: string;
  className?: string;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const [options, setOptions] = useState(false);
  const [manual, setManual] = useState<string | null>(null);
  function actions(expanded: boolean) {
    const props = {
      compact: !expanded,
      showLabel: expanded,
      onBlocked: setManual,
      className: expanded ? "w-full gap-2 rounded-lg px-3 py-3 text-sm" : "",
    };
    return (
      <>
        <CopyValue
          {...props}
          label={expanded ? "原文" : label}
          value={() => lines.map((line) => line.text).join("\n\n")}
        />
        <CopyValue
          {...props}
          icon={ClipboardClock}
          label={expanded ? "带时间戳的原文" : label + "（带时间戳）"}
          value={() =>
            lines.map((line) => `[${offset(line.start_ms, true)}] ${line.text}`).join("\n\n")
          }
        />
      </>
    );
  }

  return (
    <div className={cn("shrink-0", className)}>
      <div className="flex [@media(hover:none)]:hidden">{actions(false)}</div>
      <button
        type="button"
        ref={trigger}
        className="hidden size-8 place-items-center rounded-lg text-muted hover:bg-accent-soft [@media(hover:none)]:grid"
        aria-label={label + "复制选项"}
        aria-haspopup="dialog"
        onClick={() => setOptions(true)}
      >
        <Ellipsis aria-hidden className="size-5" />
      </button>
      {(options || manual !== null) && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open) {
              setOptions(false);
              setManual(null);
              if (options) trigger.current?.focus({ preventScroll: true });
            }
          }}
        >
          <DialogContent className="max-w-sm">
            <DialogTitle>{manual !== null ? "手动复制逐字稿" : "复制" + label}</DialogTitle>
            {manual !== null ? (
              <>
                <DialogDescription>浏览器无法直接写入剪贴板，请复制下方文字。</DialogDescription>
                <textarea
                  aria-label="待复制的逐字稿"
                  className="mt-3 h-36 w-full resize-none rounded-lg border border-border p-3 text-sm text-ink"
                  readOnly
                  ref={selectManualText}
                  value={manual}
                />
              </>
            ) : (
              <>
                <DialogDescription className="line-clamp-2 break-words">
                  {lines.length === 1 && lines[0]
                    ? `[${offset(lines[0].start_ms, true)}] ${lines[0].text}`
                    : "带时间戳时，每段文字前会附上该段的起始时间。"}
                </DialogDescription>
                <div className="mt-3">{actions(true)}</div>
              </>
            )}
          </DialogContent>
        </Dialog>
      )}
    </div>
  );
}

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

export const TranscriptRow = memo(function TranscriptRow({
  line,
  continuation,
  current,
  playing,
  keyword,
  onSeek,
  ref,
}: {
  line: Segment;
  continuation: boolean;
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
      className={cn("group flow-root px-1 py-2", continuation && "pt-0")}
    >
      <TranscriptCopy
        className={cn("float-right -my-1 -mr-1 ml-1", showOnHover)}
        label="本段逐字稿"
        lines={[line]}
      />
      {!continuation && (
        <div className="mb-1 flex items-center gap-2 text-[13px] leading-6 text-muted">
          <span
            aria-hidden
            className="grid size-5 place-items-center rounded-full bg-accent text-accent-foreground"
          >
            <AudioLines className="size-3.5" />
          </span>
          说话人
          <ReadingTime item={line} onSeek={onSeek} />
        </div>
      )}
      <p className="whitespace-pre-wrap break-words text-[length:var(--read-size)] leading-[var(--read-line)] text-zinc-700 dark:text-zinc-200">
        {continuation && (
          <span className="mr-2">
            <ReadingTime item={line} onSeek={onSeek} />
          </span>
        )}
        <span
          data-source={line.start_ms}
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
});

export function TimelineRow({
  keyword = "",
  topic,
  selected,
  playing,
  onSeek,
  onLocate,
}: {
  keyword?: string;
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
        data-source={topic.start_ms ?? ""}
        className="select-text rounded text-left text-[length:var(--read-size)] leading-[var(--read-line)] break-words before:float-right before:h-6 before:w-7"
        title="定位逐字稿引用"
        onClick={(e) => {
          if (!e.detail || !window.getSelection()?.toString()) onLocate();
        }}
      >
        <strong className={cn("mr-1.5 font-semibold", !selected && !playing && "text-ink")}>
          {highlight(topic.heading, keyword, false)}
        </strong>{" "}
        {highlight(topic.summary, keyword, false)}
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
