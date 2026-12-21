import { Textarea } from "../../components/ui/textarea";
import { Copy, AudioLines, ClipboardClock, Ellipsis } from "lucide-react";
import { memo, useRef, useState } from "react";
import type { ApiSchemas } from "../../api/client";
import { CopyValue } from "../../components/CopyValue";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
} from "../../components/ui/dialog";
import { cn } from "../../lib/utils";
import { offset } from "./playbackTime";
import { keywordPattern, type ReadingSentence } from "./transcriptGroups";

type Segment = ApiSchemas["TranscriptSegment"];
type Topic = ApiSchemas["TimelineEntry"];
type Seek = ((ms: number) => void) | undefined;

const showOnHover =
  "[@media(hover:hover)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100";

function selectManualText(node: HTMLTextAreaElement | null) {
  node?.focus();
  node?.select();
}

function copyStamp(line: Segment, origin: number) {
  const kind = "timing" in line ? line.timing : undefined;
  const label = kind === "sentence" ? "≈" : kind === "nearby" ? "片段 ≈" : "";
  return `[${label}${offset(line.start_ms - origin, true)}] ${line.text}`;
}

export function TranscriptCopy({
  lines,
  label,
  className,
  origin = 0,
}: {
  lines: readonly Segment[];
  label: string;
  className?: string;
  origin?: number;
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
          value={() => lines.map((line) => copyStamp(line, origin)).join("\n\n")}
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
          <DialogContent variant="confirm">
            <DialogHeader>
              <DialogTitle icon={Copy}>
                {manual !== null ? "手动复制逐字稿" : "复制" + label}
              </DialogTitle>
            </DialogHeader>
            <DialogBody>
              {manual !== null ? (
                <>
                  <DialogDescription>浏览器无法直接写入剪贴板，请复制下方文字。</DialogDescription>
                  <Textarea
                    aria-label="待复制的逐字稿"
                    className="mt-3 h-36 resize-none"
                    readOnly
                    ref={selectManualText}
                    value={manual}
                  />
                </>
              ) : (
                <>
                  <DialogDescription className="line-clamp-2 break-words">
                    {lines.length === 1 && lines[0]
                      ? copyStamp(lines[0], origin)
                      : "带时间戳时，每段文字前会附上该段的起始时间。"}
                  </DialogDescription>
                </>
              )}
            </DialogBody>
            {manual === null && <DialogFooter className="block">{actions(true)}</DialogFooter>}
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
  origin = 0,
}: {
  item: Segment | Topic;
  onSeek: Seek;
  topic?: boolean;
  origin?: number;
}) {
  const { start_ms: start, end_ms: end } = item;
  if (start === null) return <span className="text-xs leading-6 text-muted">时间未知</span>;
  const estimated = "timing" in item && !!item.timing;
  const time =
    (estimated ? ("timing" in item && item.timing === "nearby" ? "片段 ≈" : "≈") : "") +
    offset(start - origin, estimated).replace(/^00:/, "");
  const range =
    offset(start - origin, true) + (end === null ? "" : " – " + offset(end - origin, true));
  const style = "whitespace-nowrap text-[13px] leading-6 tabular-nums";
  return onSeek ? (
    <button
      type="button"
      title={`定位录像 · ${estimated ? "语音定位 " + offset(start - origin, true) : range}`}
      aria-label={`${topic ? "定位主题录像" : "定位录像"} ${offset(start - origin)}`}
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

function transcriptHighlight(text: string, keyword: string, activeHit: number | undefined) {
  if (!keyword) return text;
  const parts: React.ReactNode[] = [];
  let start = 0;
  for (const [index, match] of Array.from(text.matchAll(keywordPattern(keyword))).entries()) {
    parts.push(text.slice(start, match.index));
    parts.push(
      <mark
        key={match.index}
        data-active-search-hit={index === activeHit ? "true" : undefined}
        aria-current={index === activeHit ? "true" : undefined}
        className={cn(
          "rounded-sm box-decoration-clone",
          index === activeHit
            ? "bg-orange-500 text-white dark:bg-orange-500"
            : "bg-orange-100 text-orange-950 dark:bg-orange-900/60 dark:text-orange-100",
        )}
      >
        {match[0]}
      </mark>,
    );
    start = match.index + match[0].length;
  }
  parts.push(text.slice(start));
  return parts;
}

export const TranscriptParagraph = memo(function TranscriptParagraph({
  lines,
  currentId,
  playingId,
  keyword,
  activeHit,
  onSelect,
  canSeek,
  target,
  origin,
}: {
  lines: readonly ReadingSentence[];
  currentId: string | undefined;
  playingId: string | undefined;
  keyword: string;
  activeHit: { lineId: string; occurrence: number } | undefined;
  onSelect: (line: ReadingSentence) => void;
  canSeek: (ms: number) => boolean;
  target: React.Ref<HTMLElement>;
  origin: number;
}) {
  const first = lines[0];
  if (!first) return null;
  const active =
    lines.find((line) => line.id === currentId) ?? lines.find((line) => line.id === playingId);
  const found = lines.find((line) => line.id === activeHit?.lineId);
  const copyLine = found ?? active;
  const copied = copyLine ? [copyLine] : lines;
  return (
    <div
      data-transcript-paragraph={first.id}
      data-selected={active ? "true" : undefined}
      className={cn(
        "group my-1 rounded-lg border border-transparent px-2.5 py-2.5",
        active && "border-sky-100/80 bg-sky-50/50 dark:border-accent/20 dark:bg-accent/5",
      )}
    >
      <div className="mb-1 flex items-center gap-2 text-[13px] leading-6 text-muted">
        <span
          aria-hidden
          className="grid size-5 shrink-0 place-items-center rounded-full bg-accent text-accent-foreground"
        >
          <AudioLines className="size-3.5" />
        </span>
        说话人
        <ReadingTime
          item={first}
          origin={origin}
          onSeek={canSeek(first.start_ms) ? () => onSelect(first) : undefined}
        />
        <TranscriptCopy
          className={cn("ml-auto -my-1", showOnHover)}
          label={copied.length === 1 ? "本段逐字稿" : "本大段逐字稿"}
          lines={copied}
          origin={origin}
        />
      </div>
      <div className="whitespace-pre-wrap break-words text-[length:var(--read-size)] leading-[var(--read-line)] text-ink">
        {lines.map((line, index) => {
          const current = line.id === currentId;
          const playing = line.id === playingId;
          return (
            <article
              key={line.id}
              data-segment-id={line.id}
              data-source-segment-ids={line.sourceIds.join(" ")}
              data-source-char-start={line.sourceOffset}
              aria-current={current || (playing && "time")}
              className="inline"
            >
              {index > 0 && " "}
              <span
                ref={current ? target : null}
                role="button"
                tabIndex={0}
                data-source={line.start_ms}
                data-display-source={line.start_ms - origin}
                data-playing-transcript={playing ? "true" : undefined}
                title={`${line.timing === "sentence" ? "句首估计" : line.timing === "nearby" ? "语音片段起点" : "分片级时间"} ${offset(line.start_ms - origin, true)}${line.timing ? "" : " – " + offset(line.end_ms - origin, true)}${line.complete ? "" : " · 句末待确认"}${canSeek(line.start_ms) ? " · 定位录像" : " · 录像不可用"}`}
                aria-pressed={current || playing}
                className={cn(
                  "cursor-pointer select-text scroll-my-2 rounded-sm box-decoration-clone focus-visible:outline-2 focus-visible:outline-accent",
                  current || playing
                    ? "bg-sky-200/70 text-blue-950 dark:bg-accent-soft dark:text-blue-200"
                    : "hover:bg-sky-100/70 dark:hover:bg-accent-soft",
                )}
                onClick={(event) => {
                  if (!event.detail || !window.getSelection()?.toString()) onSelect(line);
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    onSelect(line);
                  }
                }}
              >
                {transcriptHighlight(
                  line.text,
                  keyword,
                  activeHit?.lineId === line.id ? activeHit.occurrence : undefined,
                )}
              </span>
            </article>
          );
        })}
      </div>
    </div>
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
