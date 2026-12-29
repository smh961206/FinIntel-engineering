import { Info } from "lucide-react";
import { useRef, useState, type ReactNode, type RefObject } from "react";
import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { readableSummary } from "./digestText";
import { ReadingPlaceholder } from "./ReadingPlaceholder";
import { ReadingNumberedHeading, ReadingText, SearchableReading } from "./ReadingNavigation";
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

function NumberedCard({
  index,
  heading,
  chapter = false,
  children,
}: {
  index: number;
  heading: string;
  chapter?: boolean;
  children: ReactNode;
}) {
  const Heading = chapter ? "h3" : "h4";
  const primary = index % 2 === 0;
  const number = topicNumber(index);
  return (
    <section
      className={
        primary
          ? "min-w-0 border-t-2 border-topic-primary/55 bg-topic-primary/5 px-3.5 py-3 text-topic-primary"
          : "min-w-0 border-t-2 border-topic-secondary/55 bg-topic-secondary/5 px-3.5 py-3 text-topic-secondary"
      }
    >
      <Heading className="mb-2 flex items-baseline gap-2 border-b border-dotted border-current/35 pb-2 font-semibold">
        <ReadingNumberedHeading
          number={number}
          title={heading}
          searchableNumber={chapter}
          badgeClass={
            primary
              ? "shrink-0 rounded-xs bg-topic-primary px-1 text-[11px] leading-4 text-surface tabular-nums"
              : "shrink-0 rounded-xs bg-topic-secondary px-1 text-[11px] leading-4 text-surface tabular-nums"
          }
        />
      </Heading>
      {children}
    </section>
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
    view.status,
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
    ...chapters.map((group, i) =>
      [
        view.chapterOnly ? topicNumber(i) + "　" + group.heading : group.heading,
        ...group.items.map((row) => [row.heading, bullets(row.text)].filter(Boolean).join("\n")),
      ].join("\n"),
    ),
    notice,
  ]
    .filter(Boolean)
    .join("\n\n");
}

function SummaryArticle({ view }: { view: SummaryLayout }) {
  const { title, lead, points, topics, notes, responses, chapters, notice } = view;
  return (
    <>
      <header className={view.chapterOnly ? "space-y-3" : "space-y-1.5"}>
        <div className="flex flex-wrap items-center gap-2.5">
          <h2 className="text-xl font-semibold leading-7 tracking-tight">
            <ReadingText text={title} />
          </h2>
          {view.chapterOnly && (
            <span className="rounded-sm bg-surface-muted px-2 py-0.5 text-xs text-secondary tabular-nums">
              共 {chapters.length} 章
            </span>
          )}
        </div>
        {view.status && (
          <p
            className={
              view.chapterOnly
                ? "flex items-start gap-2 border-l-2 border-accent/60 bg-accent-soft/65 px-3 py-2 text-info"
                : "text-sm text-secondary"
            }
          >
            {view.chapterOnly && <Info aria-hidden="true" className="mt-1 size-3.5 shrink-0" />}
            <span>
              <ReadingText text={view.status} />
            </span>
          </p>
        )}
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
              <NumberedCard key={row.text} index={i} heading={row.heading}>
                <Bullets text={row.text} />
              </NumberedCard>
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
      {view.chapterOnly ? (
        <div className="space-y-2.5 text-sm leading-6">
          {chapters.map((group, i) => (
            <NumberedCard key={i} chapter index={i} heading={group.heading}>
              <div className="text-secondary">
                {group.items.map((row) => (
                  <Bullets key={row.text} text={row.text} />
                ))}
              </div>
            </NumberedCard>
          ))}
        </div>
      ) : (
        chapters.length > 0 && (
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
        )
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
  summary,
  progress,
  liveTitle,
  panel,
  active = true,
}: {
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
      <ReadingPlaceholder
        panel="总结"
        status={{ label: "暂无", tone: "neutral" }}
        title="暂无可用总结。"
      />
    );
  }
  const previous =
    progress?.task_id &&
    summary.task_id &&
    progress.task_id !== summary.task_id &&
    ["WAITING", "PROCESSING", "FAILED", "CANCELLED"].includes(progress.summary_state);
  const description =
    !summary.simulated && summary.version
      ? (previous ? "仍在阅读旧稿" : "当前稿") + " · " + summary.version
      : undefined;
  return (
    <SearchableReading
      label="总结"
      panel={panel ?? fallback}
      active={active}
      revision={view}
      copy={
        <CopyValue
          compact
          label="整场总结"
          description={description}
          value={() => plainText(view, liveTitle)}
          onBlocked={setManual}
        />
      }
    >
      <div
        ref={panel ?? fallback}
        tabIndex={0}
        className="app-scrollbar min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        <article className="@container min-w-0 space-y-5 px-4 pt-4 pb-6 text-[13px] leading-[1.75] text-ink [overflow-wrap:anywhere] sm:px-5">
          <ManualCopy text={manual} close={() => setManual(null)} />
          <SummaryArticle view={view} />
        </article>
      </div>
    </SearchableReading>
  );
}
