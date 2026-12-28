import { useMemo, useRef, useState, type RefObject } from "react";
import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { summaryHighlights } from "./digestText";
import { ReadingText, SearchableReading } from "./ReadingNavigation";

export function LiveSummary({
  summary,
  liveTitle,
  panel,
  active = true,
}: {
  summary: ApiSchemas["LiveTranscriptSummary"];
  liveTitle?: string;
  panel?: RefObject<HTMLDivElement | null>;
  active?: boolean;
}) {
  const highlights = useMemo(() => summaryHighlights(summary), [summary]);
  const fallback = useRef<HTMLDivElement>(null);
  const [manual, setManual] = useState<string | null>(null);
  const { title, lead, points } = highlights;
  const sessionTitle = liveTitle?.trim();
  if (!lead && !points.length) {
    return (
      <p role="status" className="px-4 py-6 text-sm text-secondary">
        暂无可用总结。
      </p>
    );
  }
  function copyText() {
    return [
      sessionTitle !== title ? sessionTitle : "",
      title,
      lead,
      points.map((point) => "- " + point).join("\n"),
    ]
      .filter(Boolean)
      .join("\n\n");
  }

  return (
    <SearchableReading
      label="总结"
      panel={panel ?? fallback}
      active={active}
      revision={highlights}
      copy={<CopyValue compact label="整场总结" value={copyText} onBlocked={setManual} />}
    >
      <div
        ref={panel ?? fallback}
        tabIndex={0}
        className="app-scrollbar min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        <article className="min-w-0 space-y-4 px-4 pt-4 pb-6 text-[length:var(--read-size)] leading-[var(--read-line)] text-ink [overflow-wrap:anywhere] sm:px-6">
          <h2 className="text-xl font-semibold leading-8 tracking-tight">
            <ReadingText text={title} />
          </h2>
          <ManualCopy text={manual} close={() => setManual(null)} />
          {lead && (
            <p className="whitespace-pre-line">
              <ReadingText text={lead} />
            </p>
          )}
          {points.length > 0 && (
            <ul className="list-disc space-y-3 pl-5 marker:text-accent">
              {points.map((point) => (
                <li key={point} className="whitespace-pre-line">
                  <ReadingText text={point} />
                </li>
              ))}
            </ul>
          )}
        </article>
      </div>
    </SearchableReading>
  );
}
