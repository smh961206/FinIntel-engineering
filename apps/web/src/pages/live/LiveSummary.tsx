import { useState } from "react";
import { Link } from "react-router-dom";

import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { liveTaskHref } from "../taskPresentation";
import { summaryTitle } from "./summaryTitle";

type Summary = ApiSchemas["LiveTranscriptSummary"];

export function LiveSummary({ summary, liveTitle }: { summary: Summary; liveTitle?: string }) {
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
    <article className="@container min-w-0 space-y-5 px-4 pb-6 text-sm leading-6 text-ink [overflow-wrap:anywhere] sm:px-6">
      <header className="sticky top-0 z-10 flex items-start justify-between gap-3 bg-surface pt-4 pb-2">
        <h2 className="min-w-0 text-xl font-semibold leading-8 tracking-tight">{title}</h2>
        <CopyValue compact label="整场总结" value={copyText} onBlocked={setManual} />
      </header>
      <ManualCopy text={manual} close={() => setManual(null)} />
      <p className="whitespace-pre-wrap text-secondary">
        <strong className="font-semibold text-ink">{brief.heading}：</strong>
        {brief.text}
      </p>
      {body.groups.map((group) => (
        <SummaryGroup key={group.label} {...group} />
      ))}
      {body.chapters.length > 0 && (
        <div className="space-y-6 border-t border-border pt-5">
          {body.chapters.map(([name, items], i) => (
            <section key={name} className="space-y-3">
              <h3 className="text-base font-semibold leading-7">{sectionTitle(i, name)}</h3>
              {items.map((row, j) => (
                <div className="space-y-1" key={j}>
                  {row.heading && (
                    <h4 className="font-semibold">{subheading(row.heading, j, items.length)}</h4>
                  )}
                  <p className="whitespace-pre-wrap text-secondary">{row.text}</p>
                </div>
              ))}
            </section>
          ))}
        </div>
      )}
      {summary.task_id && (
        <footer className="border-t border-border pt-4 text-xs text-secondary">
          <Link
            className="inline-flex items-center rounded-sm font-medium text-accent hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
            to={liveTaskHref(summary.task_id, summary.session_id)}
          >
            查看生成任务
          </Link>
        </footer>
      )}
    </article>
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

type Row = Pick<Summary["brief"], "heading" | "text">;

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
  const chapters = new Map<string, Row[]>();
  const overview = new Map<string, Row[]>();
  for (const block of summary.sections) {
    const [kind, topic, sub] = block.heading.split("｜");
    const structured = summary.brief.heading === "主题摘要" && topic && kind;
    if (structured && groups.some(([tag]) => kind === tag)) {
      const list = overview.get(kind) ?? [];
      list.push({ heading: topic, text: block.text });
      overview.set(kind, list);
    } else {
      const detail = structured && kind === "详述" && sub;
      const name = detail ? topic : block.heading;
      const list = chapters.get(name) ?? [];
      list.push({ heading: detail ? sub : "", text: block.text });
      chapters.set(name, list);
    }
  }
  return {
    groups: groups.flatMap(([key, label]) => {
      const items = overview.get(key);
      return items ? [{ label, items }] : [];
    }),
    chapters: [...chapters],
  };
}

function SummaryGroup({ label, items }: Group) {
  if (label === "重点专题")
    return (
      <section className="space-y-2.5">
        <h3 className="text-base font-semibold">{label}</h3>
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
                {row.heading}
              </h4>
              <p className="whitespace-pre-wrap text-[13px]">{row.text}</p>
            </div>
          ))}
        </div>
      </section>
    );
  if (label === "互动与回应")
    return (
      <section className="space-y-2.5">
        <h3 className="text-base font-semibold">{label}</h3>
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
                  {row.heading}
                </th>
                <td className="p-2 text-secondary">{row.text}</td>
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
      <h3 className="mb-2 border-b border-dotted border-current/30 pb-2 font-semibold">{label}</h3>
      <ul className="list-disc space-y-1.5 pl-4 text-secondary marker:text-accent">
        {items.map((row, i) => (
          <li key={i}>
            <strong className="font-medium text-ink">{row.heading}：</strong>
            {row.text}
          </li>
        ))}
      </ul>
    </section>
  );
}
