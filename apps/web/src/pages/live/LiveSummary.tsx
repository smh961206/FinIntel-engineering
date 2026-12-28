import { useRef, useState, type RefObject } from "react";
import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { readableSummary } from "./digestText";
import { ReadingText, SearchableReading } from "./ReadingNavigation";
import type { SummaryLayout } from "./summaryLayout";

function topicNumber(index: number) {
  return String(index + 1).padStart(2, "0");
}

const sentences = new Intl.Segmenter("zh-CN", { granularity: "sentence" });

function lines(text: string) {
  return text
    .split(/\n+/u)
    .flatMap((paragraph) => Array.from(sentences.segment(paragraph), (part) => part.segment))
    .map((line) => line.replace(/^\s*[-•·]\s+/u, "").trim())
    .filter(Boolean);
}

function Bullets({ text }: { text: string }) {
  return (
    <ul className="list-disc space-y-1 pl-4">
      {lines(text).map((line, i) => (
        <li key={i}>
          <ReadingText text={line} />
        </li>
      ))}
    </ul>
  );
}

function plainText(view: SummaryLayout, liveTitle?: string) {
  const { title, lead, points, topics, notes, responses, chapters, notice } = view;
  function bullets(text: string) {
    return lines(text)
      .map((line) => "- " + line)
      .join("\n");
  }
  return [
    liveTitle?.trim() === title ? "" : liveTitle?.trim(),
    title,
    lead && "主题摘要：" + lead,
    points.length > 0 && ["核心结论", ...points.map((point) => "- " + point)].join("\n"),
    topics.length > 0 &&
      [
        "重点专题",
        ...topics.map((row, i) => topicNumber(i) + " " + row.heading + "\n" + bullets(row.text)),
      ].join("\n"),
    notes.length > 0 &&
      ["补充要点", ...notes.map((row) => "- " + row.heading + "：" + row.text)].join("\n"),
    responses.length > 0 &&
      [
        "网友互动与回应",
        "互动主题\t具体内容与回应",
        ...responses.map((row) => row.heading + "\t" + row.text),
      ].join("\n"),
    ...chapters.map((group) =>
      [
        group.heading,
        ...group.items.map((row) => [row.heading, bullets(row.text)].filter(Boolean).join("\n")),
      ].join("\n"),
    ),
    notice,
  ]
    .filter(Boolean)
    .join("\n\n");
}

function SummaryArticle({ view, action }: { view: SummaryLayout; action?: React.ReactNode }) {
  const { title, lead, points, topics, notes, responses, chapters, notice } = view;
  return (
    <>
      <header className="space-y-1.5">
        <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1">
          <h2 className="min-w-0 flex-[1_1_14rem] text-xl font-semibold leading-7 tracking-tight">
            <ReadingText text={title} />
          </h2>
          {action}
        </div>
        {lead && (
          <p className="whitespace-pre-line text-secondary">
            <ReadingText text="主题摘要：" />
            <span>
              <ReadingText text={lead} />
            </span>
          </p>
        )}
      </header>
      {points.length > 0 && (
        <section className="border-t-2 border-accent/60 bg-accent-soft/65 px-3.5 py-3 text-info">
          <h3 className="mb-2 border-b border-dotted border-accent/40 pb-2 font-semibold text-accent">
            <ReadingText text="核心结论" />
          </h3>
          <ul className="list-disc space-y-1 pl-4 marker:text-accent">
            {points.map((point) => (
              <li key={point} className="whitespace-pre-line">
                <ReadingText text={point} />
              </li>
            ))}
          </ul>
        </section>
      )}
      {topics.length > 0 && (
        <section className="space-y-2.5">
          <h3 className="text-[15px] font-semibold">
            <ReadingText text="重点专题" />
          </h3>
          <div className={topics.length > 1 ? "grid gap-2.5 @min-[26rem]:grid-cols-2" : ""}>
            {topics.map((row, i) => (
              <div
                key={row.text}
                className={
                  i === 0
                    ? "min-w-0 border-t-2 border-topic-primary/55 bg-topic-primary/5 px-3.5 py-3 text-topic-primary"
                    : "min-w-0 border-t-2 border-topic-secondary/55 bg-topic-secondary/5 px-3.5 py-3 text-topic-secondary"
                }
              >
                <h4 className="mb-2 flex items-baseline gap-2 border-b border-dotted border-current/35 pb-2 font-semibold">
                  <span
                    className={
                      i === 0
                        ? "rounded-xs bg-topic-primary px-1 text-[11px] leading-4 text-surface"
                        : "rounded-xs bg-topic-secondary px-1 text-[11px] leading-4 text-surface"
                    }
                  >
                    {topicNumber(i)}
                  </span>
                  <span>
                    <ReadingText text={row.heading} />
                  </span>
                </h4>
                <Bullets text={row.text} />
              </div>
            ))}
          </div>
        </section>
      )}
      {notes.length > 0 && (
        <section className="space-y-2.5">
          <h3 className="text-[15px] font-semibold">
            <ReadingText text="补充要点" />
          </h3>
          <ul className="list-disc space-y-1 bg-surface-muted py-3 pr-3 pl-8 text-secondary marker:text-ink">
            {notes.map((row) => (
              <li key={row.text} className="whitespace-pre-line">
                <strong className="font-medium text-ink">
                  <ReadingText text={row.heading} />：
                </strong>
                <ReadingText text={row.text} />
              </li>
            ))}
          </ul>
        </section>
      )}
      {responses.length > 0 && (
        <section className="space-y-2.5">
          <h3 className="text-[15px] font-semibold">
            <ReadingText text="网友互动与回应" />
          </h3>
          <table
            aria-label="网友互动与回应"
            className="data-table w-full table-fixed border-y border-t-secondary border-b-border text-left"
          >
            <thead>
              <tr>
                <th scope="col" className="w-[29%] px-1.5 py-2 font-semibold @min-[32rem]:w-36">
                  <ReadingText text="互动主题" />
                </th>
                <th scope="col" className="px-1.5 py-2 font-semibold">
                  <ReadingText text="具体内容与回应" />
                </th>
              </tr>
            </thead>
            <tbody>
              {responses.map((row) => (
                <tr key={row.text} className="border-t border-dotted border-border align-top">
                  <th scope="row" className="px-1.5 py-2 font-medium">
                    <ReadingText text={row.heading} />
                  </th>
                  <td className="whitespace-pre-line px-1.5 py-2 text-secondary">
                    <ReadingText text={row.text} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
      {chapters.length > 0 && (
        <div className="space-y-5 border-t border-border pt-5 text-sm leading-6">
          {chapters.map((group) => (
            <section key={group.heading} className="space-y-3">
              <h3 className="text-base font-semibold">
                <ReadingText text={group.heading} />
              </h3>
              {group.items.map((row) => (
                <div key={row.text} className="space-y-2 text-secondary">
                  {row.heading && (
                    <h4 className="font-medium text-ink">
                      <ReadingText text={row.heading} />
                    </h4>
                  )}
                  <Bullets text={row.text} />
                </div>
              ))}
            </section>
          ))}
        </div>
      )}
      {notice && (
        <p className="text-xs leading-5 text-muted">
          <ReadingText text={notice} />
        </p>
      )}
    </>
  );
}

export function LiveSummary({
  action,
  summary,
  progress,
  liveTitle,
  panel,
  active = true,
}: {
  action?: React.ReactNode;
  summary: ApiSchemas["LiveTranscriptSummary"];
  progress?: ApiSchemas["LiveAnalysisProgress"] | null | undefined;
  liveTitle?: string;
  panel?: RefObject<HTMLDivElement | null>;
  active?: boolean;
}) {
  const view = readableSummary(summary);
  const fallback = useRef<HTMLDivElement>(null);
  const [manual, setManual] = useState<string | null>(null);
  if (!view) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-6 text-sm text-secondary">
        <p role="status">暂无可用总结。</p>
        {action}
      </div>
    );
  }
  return (
    <SearchableReading
      label="总结"
      panel={panel ?? fallback}
      active={active}
      revision={view}
      copy={
        <div className="flex items-center gap-1 text-xs text-muted">
          {!summary.simulated && summary.version && (
            <span title={summary.version}>
              {progress?.task_id &&
              summary.task_id &&
              progress.task_id !== summary.task_id &&
              ["WAITING", "PROCESSING", "FAILED", "CANCELLED"].includes(progress.summary_state)
                ? "仍在阅读旧稿"
                : "当前稿"}{" "}
              · {summary.version.slice(0, 8)}
            </span>
          )}
          <CopyValue
            compact
            label="整场总结"
            value={() => plainText(view, liveTitle)}
            onBlocked={setManual}
          />
        </div>
      }
    >
      <div
        ref={panel ?? fallback}
        tabIndex={0}
        className="app-scrollbar min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        <article className="@container min-w-0 space-y-5 px-4 pt-4 pb-6 text-[13px] leading-[1.75] text-ink [overflow-wrap:anywhere] sm:px-5">
          <ManualCopy text={manual} close={() => setManual(null)} />
          <SummaryArticle view={view} action={action} />
        </article>
      </div>
    </SearchableReading>
  );
}
