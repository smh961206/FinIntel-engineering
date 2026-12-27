import { ReadingText } from "./ReadingNavigation";
import { AudioLines } from "lucide-react";
import { memo, useState } from "react";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { cn } from "../../lib/utils";
import { offset } from "./playbackTime";
import { railTopicLabel } from "./playbackTopicLabel";
import { keywordPattern, layoutLabels, type ReadingSentence } from "./transcriptGroups";

type Segment = ApiSchemas["TranscriptSegment"];
type Topic = ApiSchemas["TimelineEntry"];
type Seek = ((ms: number) => void) | undefined;

const showOnHover =
  "[@media(hover:hover)]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100";

export function TranscriptCopy({
  lines,
  label,
  className,
}: {
  lines: readonly Pick<Segment, "text">[];
  label: string;
  className?: string;
}) {
  const [manual, setManual] = useState<string | null>(null);
  return (
    <>
      <CopyValue
        compact
        className={className ?? ""}
        label={label}
        value={() => lines.map((line) => line.text).join("\n\n")}
        onBlocked={setManual}
      />
      <ManualCopy text={manual} close={() => setManual(null)} />
    </>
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
    offset(start - origin).replace(/^00:/, "");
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
  origin,
}: {
  lines: readonly ReadingSentence[];
  currentId: string | undefined;
  playingId: string | undefined;
  keyword: string;
  activeHit: { lineId: string; occurrence: number } | undefined;
  onSelect: (line: ReadingSentence) => void;
  canSeek: (ms: number) => boolean;
  origin: number;
}) {
  const first = lines[0];
  if (!first) return null;
  const active =
    lines.find((line) => line.id === currentId) ?? lines.find((line) => line.id === playingId);
  const found = lines.find((line) => line.id === activeHit?.lineId);
  const copyLine = found ?? active;
  const copied = copyLine ? [copyLine] : lines;
  const sources = [...new Set(lines.flatMap((line) => line.layoutSources))];
  return (
    <div
      data-transcript-paragraph={first.id}
      data-selected={active ? "true" : undefined}
      className={cn(
        "group my-1 rounded-lg border border-transparent px-2.5 py-2.5",
        active && "border-sky-100/80 bg-sky-50/50 dark:border-accent/20 dark:bg-accent/5",
      )}
    >
      <div className="mb-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] leading-6 text-muted select-none">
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
        <span className="min-w-0 text-xs leading-5">
          <span className="sr-only">本段排版来源</span>
          {sources.map((source) => layoutLabels[source]).join(" · ")}
        </span>
        <TranscriptCopy
          className={cn("ml-auto -my-1", showOnHover)}
          label={copied.length === 1 ? "本段逐字稿" : "本大段逐字稿"}
          lines={copied}
        />
      </div>
      <div className="whitespace-pre-wrap break-words text-[length:var(--read-size)] leading-[var(--read-line)] text-ink">
        {lines.map((line, index) => {
          const current = line.id === currentId;
          const playing = line.id === playingId;
          const sourceHint =
            sources.length > 1
              ? line.layoutSources.map((source) => layoutLabels[source]).join(" · ")
              : undefined;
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
                role="button"
                tabIndex={0}
                aria-description={sourceHint}
                data-source={line.start_ms}
                data-playing-transcript={playing ? "true" : undefined}
                title={`${line.timing === "sentence" ? "句首估计" : line.timing === "nearby" ? "语音片段起点" : "分片级时间"} ${offset(line.start_ms - origin, true)}${line.timing ? "" : " – " + offset(line.end_ms - origin, true)}${line.complete ? "" : " · 句末待确认"}${sourceHint ? " · " + sourceHint : ""}${canSeek(line.start_ms) ? " · 定位录像" : " · 录像不可用"}`}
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
  origin = 0,
  topic,
  playing,
  onSeek,
  onTranscript,
}: {
  origin?: number;
  topic: Topic;
  playing: boolean;
  onSeek: Seek;
  onTranscript?: (topic: Topic) => void;
}) {
  return (
    <div
      className={cn(
        "group relative grid grid-cols-[auto_minmax(0,1fr)] items-start gap-x-2.5 rounded-xl px-2.5 py-2 text-zinc-700 hover:bg-surface-muted dark:text-zinc-300",
        playing &&
          "bg-sky-100 text-blue-950 hover:bg-sky-100 dark:bg-accent-soft dark:text-blue-200 dark:hover:bg-accent-soft",
      )}
    >
      <ReadingTime item={topic} origin={origin} onSeek={onSeek} topic />
      <button
        type="button"
        aria-disabled={!onSeek}
        aria-current={playing ? "time" : undefined}
        data-source={topic.start_ms ?? ""}
        className="select-text rounded text-left text-[length:var(--read-size)] leading-[var(--read-line)] break-words before:float-right before:h-8 before:w-8"
        title={onSeek ? "定位主题录像" : "主题起点无可用录像"}
        onClick={(e) => {
          if (e.detail && window.getSelection()?.toString()) return;
          if (topic.start_ms !== null) onSeek?.(topic.start_ms);
        }}
      >
        <strong className={cn("mr-1.5 font-semibold", !playing && "text-ink")}>
          <ReadingText text={railTopicLabel(topic.heading)} />
        </strong>{" "}
        <ReadingText text={topic.summary} />
      </button>
      {onTranscript &&
        (topic.anchor_ids[0] ? (
          <Button
            type="button"
            size="compact"
            variant="ghost"
            className="col-start-2 justify-self-start px-0 text-accent pointer-coarse:min-h-11"
            data-topic-entry={topic.entry_key}
            onClick={() => onTranscript(topic)}
          >
            查看关联逐字稿
          </Button>
        ) : (
          <span className="col-start-2 text-xs leading-6 text-muted">未保留关联逐字稿</span>
        ))}
      <CopyValue
        compact
        className={cn("absolute top-1 right-1", showOnHover)}
        label="主题和摘要"
        value={[topic.heading, topic.summary].filter(Boolean).join("\n")}
      />
    </div>
  );
}
