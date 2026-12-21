import { useState } from "react";

import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";

import { summaryTitle } from "./summaryTitle";

type Summary = ApiSchemas["LiveTranscriptSummary"];

export function LiveSummary({ summary }: { summary: Summary }) {
  const [manual, setManual] = useState<string | null>(null);
  const { brief, sections } = summary;
  const title = summaryTitle(summary);

  function copyText() {
    return [
      title,
      brief.heading + "\n" + brief.text,
      ...sections.map((block, i) => sectionTitle(i, block.heading) + "\n" + block.text),
    ].join("\n\n");
  }

  return (
    <article className="@container min-w-0 space-y-5 px-4 pb-6 text-sm leading-6 text-ink [overflow-wrap:anywhere] sm:px-6">
      <header className="sticky top-0 z-10 flex items-start justify-between gap-3 bg-surface pt-4 pb-2">
        <h2 className="min-w-0 text-xl font-semibold leading-8 tracking-tight">{title}</h2>
        <CopyValue compact label="整场总结" value={copyText} onBlocked={setManual} />
      </header>
      <ManualCopy text={manual} close={() => setManual(null)} />
      <section className="border-t-2 border-accent bg-accent-soft px-4 py-3">
        <h3 className="mb-2 border-b border-dotted border-accent/40 pb-2 font-semibold text-accent">
          {brief.heading}
        </h3>
        <ul className="list-disc space-y-1 pl-4 text-secondary marker:text-accent">
          {brief.text
            .split(/\n+/)
            .filter(Boolean)
            .map((line, i) => (
              <li key={i}>{line}</li>
            ))}
        </ul>
      </section>
      {sections.length > 0 && <Overview sections={sections} />}
      {sections.length > 0 && (
        <div className="space-y-5 border-t border-border pt-5">
          {sections.map((block, i) => (
            <section key={i} className="space-y-2">
              <h3 className="text-base font-semibold">{sectionTitle(i, block.heading)}</h3>
              <p className="whitespace-pre-wrap text-secondary">{block.text}</p>
            </section>
          ))}
        </div>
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

// 概览只取已有正文首句，不按字数截断数字、引语或观点。
function lead(text: string) {
  return text.trim().split(/(?<=[。！？])(?=[^”’」』）])|\n/u, 1)[0];
}

function Overview({ sections }: { sections: Summary["sections"] }) {
  if (sections.length < 2) return null;
  const third = sections[2];
  return (
    <div className="space-y-5 text-[13px] leading-6">
      <section>
        <h3 className="mb-2.5 text-sm font-semibold">重点话题</h3>
        <div className="grid gap-2 @min-[24rem]:grid-cols-2">
          {sections.slice(0, 2).map((block, i) => (
            <div
              key={i}
              className={
                i === 0
                  ? "border-t-2 border-emerald-500/60 bg-emerald-500/5 px-4 py-3 text-emerald-800 dark:text-emerald-300"
                  : "border-t-2 border-orange-500/60 bg-orange-500/5 px-4 py-3 text-orange-800 dark:text-orange-300"
              }
            >
              <h4 className="mb-2 flex items-baseline gap-2 border-b border-dotted border-current/30 pb-2 font-semibold">
                <span className="shrink-0 rounded-xs bg-current whitespace-nowrap px-1 text-[11px] leading-4">
                  <span className="text-surface">0{i + 1}</span>
                </span>
                {block.heading}
              </h4>
              <ul className="list-disc pl-4">
                <li>{lead(block.text)}</li>
              </ul>
            </div>
          ))}
        </div>
      </section>
      {third && (
        <section>
          <h3 className="mb-2.5 text-sm font-semibold">{third.heading}</h3>
          <ul className="list-disc bg-surface-muted py-3 pr-4 pl-8 text-secondary">
            <li>{lead(third.text)}</li>
          </ul>
        </section>
      )}
      {sections.length > 3 && (
        <section>
          <h3 className="mb-2.5 text-sm font-semibold">其他话题</h3>
          <table
            aria-label="其他话题"
            className="data-table w-full table-fixed border-y border-t-secondary border-b-border text-left"
          >
            <thead>
              <tr>
                <th scope="col" className="w-1/3 p-2 font-semibold">
                  话题
                </th>
                <th scope="col" className="p-2 font-semibold">
                  内容摘录
                </th>
              </tr>
            </thead>
            <tbody>
              {sections.slice(3).map((block, i) => (
                <tr key={i} className="border-t border-dotted border-border align-top">
                  <th scope="row" className="p-2 font-medium">
                    {block.heading}
                  </th>
                  <td className="p-2 text-secondary">{lead(block.text)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
