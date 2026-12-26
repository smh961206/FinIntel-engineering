import { useState } from "react";
import { createRoot } from "react-dom/client";
import type { ApiSchemas } from "./api/client";
import { ContentTab, ContentTabs } from "./components/ui/content-tabs";
import { readingSummary } from "./pages/live/digestText";
import { LiveSummary } from "./pages/live/LiveSummary";
import { offset } from "./pages/live/playbackTime";
import { chapterHeading, summarySection } from "./pages/live/summaryTitle";
import "./styles.css";

type Summary = ApiSchemas["LiveTranscriptSummary"];

export function Preview({ summary }: { summary: Summary }) {
  const [panel, setPanel] = useState("总结");
  const reading = readingSummary(summary);
  const sections = new Map(
    reading.sections.flatMap((block) => {
      const section = summarySection(block.heading);
      const name = section
        ? [section.topic, section.sub].filter(Boolean).join(" · ")
        : chapterHeading(block.heading);
      return block.anchor_ids.map((id) => [id, name] as const);
    }),
  );
  return (
    <div className="mx-auto max-w-3xl bg-surface">
      <header className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-2 border-b border-border bg-surface px-4 py-3 sm:px-6">
        <div className="flex items-center gap-2 font-semibold">
          <span className="rounded-lg bg-accent px-2 py-1 text-white">FI</span>FinIntel{" "}
          <span className="text-xs font-normal text-muted">直播回顾</span>
        </div>
        <ContentTabs aria-label="查看方式">
          {["总结", "分片时间轴"].map((name) => (
            <ContentTab
              key={name}
              active={name === panel}
              onClick={() => {
                setPanel(name);
                window.scrollTo(0, 0);
              }}
            >
              {name}
            </ContentTab>
          ))}
        </ContentTabs>
      </header>
      <div hidden={panel !== "总结"}>
        <LiveSummary summary={summary} active={panel === "总结"} />
      </div>
      {panel === "分片时间轴" && (
        <article className="px-5 py-6">
          <h1 className="text-lg font-semibold">{reading.title}</h1>
          <p className="my-3 text-sm text-muted">
            离线标注 · 仅列出有引用的分片。时间为录像偏移，缺失区间见总结。
          </p>
          {summary.citations.map((line) => (
            <section key={line.anchor_id} className="border-t border-border py-4">
              <p className="mb-2 text-xs font-medium text-accent tabular-nums">
                {offset(line.start_ms, true)} – {offset(line.end_ms, true)}
              </p>
              <h2 className="mb-1 font-semibold">{sections.get(line.anchor_id) ?? "摘要引用"}</h2>
              <p className="text-sm leading-6 text-secondary [overflow-wrap:anywhere]">
                {line.raw_text}
              </p>
            </section>
          ))}
        </article>
      )}
    </div>
  );
}

const root = document.getElementById("root");
const data = document.getElementById("sample")?.textContent;
if (root && data) createRoot(root).render(<Preview summary={JSON.parse(data) as Summary} />);
