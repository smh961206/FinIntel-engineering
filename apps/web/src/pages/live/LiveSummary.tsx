import { readingSummary } from "./digestText";
import { ReadingText, SearchableReading } from "./ReadingNavigation";
import { useMemo, useRef, useState, type ReactNode, type RefObject } from "react";

import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { Button } from "../../components/ui/button";
import { chapterHeading, summaryGroups, summarySection } from "./summaryTitle";

type Summary = ApiSchemas["LiveTranscriptSummary"];

export function LiveSummary({
  summary: original,
  liveTitle,
  panel,
  active = true,
}: {
  summary: Summary;
  liveTitle?: string;
  panel?: RefObject<HTMLDivElement | null>;
  active?: boolean;
}) {
  const [raw, setRaw] = useState(false);
  const summary = useMemo(() => (raw ? original : readingSummary(original)), [original, raw]);
  const fallback = useRef<HTMLDivElement>(null);
  const [manual, setManual] = useState<string | null>(null);
  const { brief, title } = summary;
  const sessionTitle = liveTitle?.trim() ?? "";
  const copyLiveTitle = !!sessionTitle && sessionTitle !== title;
  const body = useMemo(() => organize(summary, raw), [summary, raw]);

  function copyText() {
    return [
      ...(copyLiveTitle ? [sessionTitle] : []),
      title,
      ...(brief.text ? [[brief.heading, brief.text].filter(Boolean).join("\n")] : []),
      ...body.groups.map(({ label, items }) =>
        [label, ...items.map((row) => "- " + row.heading + "：" + row.text)].join("\n"),
      ),
      ...body.chapters.map(([name, items]) =>
        [
          ...(name ? [name] : []),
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
      copy={
        <CopyValue
          compact
          label={raw ? "总结原稿" : "整场总结"}
          value={copyText}
          onBlocked={setManual}
        />
      }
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
            <Button
              variant="ghost"
              size="compact"
              className="shrink-0"
              onClick={() => setRaw(!raw)}
            >
              {raw ? "返回概览" : "查看原稿"}
            </Button>
          </header>
          <ManualCopy text={manual} close={() => setManual(null)} />
          {brief.text && (
            <p className="whitespace-pre-wrap text-secondary">
              {brief.heading && (
                <strong className="font-semibold text-ink">
                  <ReadingText text={brief.heading} />：
                </strong>
              )}
              <ReadingText text={brief.text} />
            </p>
          )}
          {body.overview.map((group) => (
            <SummaryGroup key={group.label} {...group} compact={body.compact} />
          ))}
          <ReadingFold label="查看完整详述" count={body.compact ? body.detailCount : 0}>
            {body.supplements.map((group) => (
              <SummaryGroup key={group.label} {...group} />
            ))}
            {body.chapters.length > 0 && (
              <div className="space-y-6 border-t border-border pt-5">
                {body.chapters.map(([name, items], i) => (
                  <section key={i} className="space-y-3">
                    {name && (
                      <h3 className="text-base font-semibold leading-7">
                        <ReadingText text={name} />
                      </h3>
                    )}
                    {items.map((row, j) => (
                      <div className="space-y-1" key={j}>
                        {row.heading && (
                          <h4 className="font-semibold">
                            <ReadingText text={subheading(row.heading, j, items.length)} />
                          </h4>
                        )}
                        <p className="whitespace-pre-wrap text-secondary">
                          <ReadingText text={row.text} />
                        </p>
                      </div>
                    ))}
                  </section>
                ))}
              </div>
            )}
          </ReadingFold>
        </article>
      </div>
    </SearchableReading>
  );
}

function ReadingFold({
  label,
  count,
  children,
}: {
  label: string;
  count: number;
  children: ReactNode;
}) {
  if (!count) return children;
  return (
    <details data-reading-fold className="group space-y-4">
      <summary className="cursor-pointer rounded-md border border-border bg-surface-muted px-3 py-2 font-medium text-accent focus-visible:outline-2 focus-visible:outline-accent">
        <span className="group-open:hidden">
          {label}（{count} 条）
        </span>
        <span className="hidden group-open:inline">收起{label.replace(/^查看/u, "")}</span>
      </summary>
      {children}
    </details>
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

type Group = { label: (typeof summaryGroups)[number][1]; items: Row[] };

function organize(summary: Summary, raw: boolean) {
  const chapters: [string, Row[]][] = [];
  const overview = new Map<string, Row[]>();
  for (const block of summary.sections) {
    if (raw) {
      chapters.push([block.heading, [{ ...block, heading: "" }]]);
      continue;
    }
    if (!block.text.trim()) continue;
    const section = summarySection(block.heading);
    if (!section) {
      // 普通章节即使统一称谓后同名，也须保留原顺序和引用。
      chapters.push([chapterHeading(block.heading), [{ ...block, heading: "" }]]);
      continue;
    }
    const { kind, topic, sub } = section;
    if (kind !== "详述") {
      const list = overview.get(kind) ?? [];
      list.push({ ...block, heading: topic });
      overview.set(kind, list);
    } else {
      const previous = chapters.at(-1);
      const row = { ...block, heading: sub };
      if (previous?.[0] === topic && previous[1][0]?.heading) previous[1].push(row);
      else chapters.push([topic, [row]]);
    }
  }
  // 去掉纯范围标题后，正文和来源仍按原顺序保留。页面和复制共用连续编号。
  if (!raw) {
    let index = 0;
    for (const chapter of chapters) {
      if (chapter[0]) chapter[0] = sectionTitle(index++, chapter[0]);
    }
  }
  const groups = summaryGroups.flatMap(([key, label]) => {
    const items = overview.get(key);
    return items ? [{ label, items }] : [];
  });
  const main = ({ label }: Group) => label === "核心结论" || label === "重点专题";
  const supplements = groups.filter((group) => !main(group));
  const detailCount =
    chapters.reduce((n, [, rows]) => n + rows.length, 0) +
    supplements.reduce((n, group) => n + group.items.length, 0);
  // 短稿直接读完。长稿先读摘要、结论和例证，按整条折叠，不截断数字或条件。
  const visible = summary.sections.filter((row) => row.text.trim());
  const compact =
    !raw && (visible.length > 8 || visible.reduce((n, row) => n + row.text.length, 0) > 800);
  return {
    groups,
    overview: groups.filter(main),
    supplements,
    detailCount,
    compact,
    chapters,
  };
}

function SummaryGroup({ label, items, compact = false }: Group & { compact?: boolean }) {
  if (compact && items.length > 2) {
    return (
      <section className="space-y-3">
        <GroupRows label={label} items={items.slice(0, 2)} />
        <ReadingFold label={`查看其余${label}`} count={items.length - 2}>
          <GroupRows label={label} items={items.slice(2)} offset={2} />
        </ReadingFold>
      </section>
    );
  }
  return <GroupRows label={label} items={items} />;
}

function GroupRows({ label, items, offset = 0 }: Group & { offset?: number }) {
  if (label === "重点专题")
    return (
      <section className="space-y-2.5">
        {!offset && (
          <h3 className="text-base font-semibold">
            <ReadingText text={label} />
          </h3>
        )}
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
                {items.length + offset > 1 && (
                  <span className="shrink-0 rounded-xs bg-current px-1 text-[11px] leading-4 tabular-nums">
                    <span className="text-surface">{String(i + offset + 1).padStart(2, "0")}</span>
                  </span>
                )}
                <ReadingText text={row.heading} />
              </h4>
              <p className="whitespace-pre-wrap text-[13px]">
                <ReadingText text={row.text} />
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
      {!offset && (
        <h3 className="mb-2 border-b border-dotted border-current/30 pb-2 font-semibold">
          <ReadingText text={label} />
        </h3>
      )}
      <ul className="list-disc space-y-1.5 pl-4 text-secondary marker:text-accent">
        {items.map((row, i) => (
          <li key={i}>
            <strong className="font-medium text-ink">
              <ReadingText text={row.heading} />：
            </strong>
            <ReadingText text={row.text} />
          </li>
        ))}
      </ul>
    </section>
  );
}
