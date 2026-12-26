import { readingSummary } from "./digestText";
import { ReadingText, SearchableReading } from "./ReadingNavigation";
import { offset } from "./playbackTime";
import { PlayCircle } from "lucide-react";
import { useMemo, useRef, useState, type RefObject, type ReactNode } from "react";

import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { summaryTitle } from "./summaryTitle";

type Summary = ApiSchemas["LiveTranscriptSummary"];

export function LiveSummary({
  summary: original,
  liveTitle,
  panel,
  active = true,
  origin = 0,
  onSeek,
  canSeek,
}: {
  summary: Summary;
  liveTitle?: string;
  panel?: RefObject<HTMLDivElement | null>;
  active?: boolean;
  origin?: number;
  onSeek?: (ms: number) => void;
  canSeek?: (ms: number) => boolean;
}) {
  const summary = useMemo(() => readingSummary(original), [original]);
  const fallback = useRef<HTMLDivElement>(null);
  const times = new Map(summary.citations.map((c) => [c.anchor_id, c.start_ms]));
  function source(row: Row) {
    if (!onSeek || !canSeek) return null;
    const start = row.anchor_ids
      .map((id) => times.get(id))
      .find(
        (ms): ms is number => ms !== undefined && Number.isFinite(ms) && ms >= 0 && canSeek(ms),
      );
    if (start === undefined) return null;
    return (
      <button
        type="button"
        className="mx-1 inline-flex items-center gap-1 rounded-control px-1 py-0.5 align-middle text-xs text-accent tabular-nums hover:bg-accent-soft"
        aria-label={`定位总结录像 ${offset(start - origin)}`}
        onClick={() => onSeek(start)}
      >
        <PlayCircle aria-hidden className="size-3.5" />
        {offset(start - origin)}
      </button>
    );
  }
  const [manual, setManual] = useState<string | null>(null);
  const { brief } = summary;
  const title = summaryTitle(summary);
  const sessionTitle = liveTitle?.trim() ?? "";
  const copyLiveTitle = !!sessionTitle && sessionTitle !== title;
  const body = organize(summary);

  function copyText() {
    return [
      ...(copyLiveTitle ? [sessionTitle] : []),
      title,
      brief.heading + "\n" + brief.text,
      ...body.groups.map(({ label, items }) =>
        [label, ...items.map((row) => "- " + row.heading + "：" + row.text)].join("\n"),
      ),
      ...body.chapters.map(([name, items], i) =>
        [
          sectionTitle(i, name),
          ...items.map(
            (row, j) =>
              (row.heading ? subheading(row.heading, j, items.length) + "\n" : "") + row.text,
          ),
        ].join("\n"),
      ),
    ].join("\n\n");
  }

  return (
    <SearchableReading
      label="总结"
      panel={panel ?? fallback}
      active={active}
      revision={summary}
      copy={<CopyValue compact label="整场总结" value={copyText} onBlocked={setManual} />}
    >
      <div
        ref={panel ?? fallback}
        tabIndex={0}
        className="app-scrollbar min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        <article className="@container min-w-0 space-y-5 px-4 pb-6 text-sm leading-6 text-ink [overflow-wrap:anywhere] sm:px-6">
          <header className="flex items-start justify-between gap-3 bg-surface pt-4 pb-2">
            <h2 className="min-w-0 text-xl font-semibold leading-8 tracking-tight">
              <ReadingText text={title} />
            </h2>
          </header>
          <ManualCopy text={manual} close={() => setManual(null)} />
          <p className="whitespace-pre-wrap text-secondary">
            <strong className="font-semibold text-ink">
              <ReadingText text={brief.heading} />：
            </strong>
            <ReadingText text={brief.text} />
            {source(brief)}
          </p>
          {body.groups.map((group) => (
            <SummaryGroup key={group.label} {...group} source={source} />
          ))}
          {body.chapters.length > 0 && (
            <div className="space-y-6 border-t border-border pt-5">
              {body.chapters.map(([name, items], i) => (
                <section key={i} className="space-y-3">
                  <h3 className="text-base font-semibold leading-7">
                    <ReadingText text={sectionTitle(i, name)} />
                  </h3>
                  {items.map((row, j) => (
                    <div className="space-y-1" key={j}>
                      {row.heading && (
                        <h4 className="font-semibold">
                          <ReadingText text={subheading(row.heading, j, items.length)} />
                        </h4>
                      )}
                      <p className="whitespace-pre-wrap text-secondary">
                        <ReadingText text={row.text} />
                        {source(row)}
                      </p>
                    </div>
                  ))}
                </section>
              ))}
            </div>
          )}
        </article>
      </div>
    </SearchableReading>
  );
}

function sectionTitle(index: number, heading: string) {
  const digits = "〇一二三四五六七八九";
  const n = index + 1;
  const label =
    n < 10
      ? digits.charAt(n)
      : n < 100
        ? (n < 20 ? "" : digits.charAt(Math.floor(n / 10))) +
          "十" +
          (n % 10 ? digits.charAt(n % 10) : "")
        : String(n);
  return label + "、" + heading;
}

type Row = Summary["brief"];

function subheading(heading: string, index: number, count: number) {
  return count === 1 ? heading : String(index + 1) + ". " + heading;
}

const groups = [
  ["结论", "核心结论"],
  ["专题", "重点专题"],
  ["要点", "补充要点"],
  ["回应", "互动与回应"],
] as const;
type Group = { label: (typeof groups)[number][1]; items: Row[] };

function organize(summary: Summary) {
  const chapters: [string, Row[]][] = [];
  const details = new Map<string, Row[]>();
  const overview = new Map<string, Row[]>();
  for (const block of summary.sections) {
    const [kind, topic, sub] = block.heading.split("｜");
    const structured = summary.brief.heading === "主题摘要" && topic && kind;
    if (structured && groups.some(([tag]) => kind === tag)) {
      const list = overview.get(kind) ?? [];
      list.push({ ...block, heading: topic, text: block.text });
      overview.set(kind, list);
    } else if (structured && kind === "详述" && sub) {
      let list = details.get(topic);
      if (!list) {
        list = [];
        details.set(topic, list);
        chapters.push([topic, list]);
      }
      list.push({ ...block, heading: sub });
    } else {
      // 普通章节即使统一称谓后同名，也须保留原顺序和引用。
      chapters.push([block.heading, [{ ...block, heading: "" }]]);
    }
  }
  return {
    groups: groups.flatMap(([key, label]) => {
      const items = overview.get(key);
      return items ? [{ label, items }] : [];
    }),
    chapters,
  };
}

function SummaryGroup({ label, items, source }: Group & { source: (row: Row) => ReactNode }) {
  if (label === "重点专题")
    return (
      <section className="space-y-2.5">
        <h3 className="text-base font-semibold">
          <ReadingText text={label} />
        </h3>
        <div className={items.length > 1 ? "grid gap-3 @min-[26rem]:grid-cols-2" : ""}>
          {items.map((row, i) => (
            <div
              key={i}
              className={
                i % 2 === 0
                  ? "border-t-2 border-emerald-500/60 bg-emerald-500/5 px-4 py-3 text-emerald-800 dark:text-emerald-300"
                  : "border-t-2 border-orange-500/60 bg-orange-500/5 px-4 py-3 text-orange-800 dark:text-orange-300"
              }
            >
              <h4 className="mb-2 flex items-baseline gap-2 border-b border-dotted border-current/30 pb-2 font-semibold">
                {items.length > 1 && (
                  <span className="shrink-0 rounded-xs bg-current px-1 text-[11px] leading-4 tabular-nums">
                    <span className="text-surface">{String(i + 1).padStart(2, "0")}</span>
                  </span>
                )}
                <ReadingText text={row.heading} />
              </h4>
              <p className="whitespace-pre-wrap text-[13px]">
                <ReadingText text={row.text} />
                {source(row)}
              </p>
            </div>
          ))}
        </div>
      </section>
    );
  if (label === "互动与回应")
    return (
      <section className="space-y-2.5">
        <h3 className="text-base font-semibold">
          <ReadingText text={label} />
        </h3>
        <table
          aria-label={label}
          className="data-table w-full table-fixed border-y border-t-secondary border-b-border text-left"
        >
          <thead>
            <tr>
              <th scope="col" className="w-1/3 p-2 font-semibold">
                互动主题
              </th>
              <th scope="col" className="p-2 font-semibold">
                具体回应
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((row, i) => (
              <tr key={i} className="border-t border-dotted border-border align-top">
                <th scope="row" className="p-2 font-medium">
                  <ReadingText text={row.heading} />
                </th>
                <td className="p-2 text-secondary">
                  <ReadingText text={row.text} />
                  {source(row)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    );
  const core = label === "核心结论";
  return (
    <section
      className={
        core
          ? "border-t-2 border-accent bg-accent-soft px-4 py-3 text-accent"
          : "bg-surface-muted px-4 py-3"
      }
    >
      <h3 className="mb-2 border-b border-dotted border-current/30 pb-2 font-semibold">
        <ReadingText text={label} />
      </h3>
      <ul className="list-disc space-y-1.5 pl-4 text-secondary marker:text-accent">
        {items.map((row, i) => (
          <li key={i}>
            <strong className="font-medium text-ink">
              <ReadingText text={row.heading} />：
            </strong>
            <ReadingText text={row.text} />
            {source(row)}
          </li>
        ))}
      </ul>
    </section>
  );
}
