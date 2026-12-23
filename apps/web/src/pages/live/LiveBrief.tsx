import { useState } from "react";

import type { ApiSchemas } from "../../api/client";
import { CopyValue, ManualCopy } from "../../components/CopyValue";

type Topic = ApiSchemas["TimelineEntry"];

function clock(ms: number) {
  const total = Math.floor(ms / 1000);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  return hours > 0
    ? [hours, minutes, seconds].map((part) => String(part).padStart(2, "0")).join(":")
    : [minutes, seconds].map((part) => String(part).padStart(2, "0")).join(":");
}

export function LiveBrief({ topics }: { topics: readonly Topic[] }) {
  const [manual, setManual] = useState<string | null>(null);
  const entries = [...topics]
    .filter((topic) => topic.heading.trim() || topic.summary.trim())
    .sort((a, b) => a.position - b.position);
  if (entries.length === 0) return null;
  const coveredTo = entries.reduce<number | null>((latest, topic) => {
    if (topic.end_ms === null) return latest;
    return latest === null ? topic.end_ms : Math.max(latest, topic.end_ms);
  }, null);
  const coverage = coveredTo === null ? "覆盖范围以时间轴为准" : `已处理至 ${clock(coveredTo)}`;
  const notice =
    `以下内容来自直播中已通过校验的实时主题，${coverage}。` +
    "尾段转写与最终校对仍可能带来修订；正式下播总结生成后会自动替换本页。";
  const copyText = () =>
    [
      "下播速报（阶段摘要）",
      notice,
      ...entries.map((topic) => `- ${topic.heading}：${topic.summary}`),
    ].join("\n\n");

  return (
    <article
      aria-label="下播速报"
      className="@container min-w-0 space-y-5 px-4 pt-4 pb-5 text-sm leading-6 text-ink [overflow-wrap:anywhere] sm:px-6"
    >
      <header className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium tracking-wide text-accent">阶段摘要</p>
          <h2 className="mt-0.5 text-xl font-semibold leading-8 tracking-tight">下播速报</h2>
        </div>
        <CopyValue compact label="下播速报" value={copyText} onBlocked={setManual} />
      </header>
      <ManualCopy text={manual} close={() => setManual(null)} />
      <p
        role="note"
        className="rounded-lg border border-accent/20 bg-accent-soft px-3 py-2.5 text-xs leading-5 text-secondary"
      >
        {notice}
      </p>
      <ol className="space-y-4">
        {entries.map((topic) => (
          <li key={topic.entry_key} className="border-l-2 border-border pl-3">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
              {topic.start_ms !== null && (
                <time className="font-mono text-xs text-muted">{clock(topic.start_ms)}</time>
              )}
              <h3 className="font-semibold leading-6">{topic.heading || "未命名主题"}</h3>
            </div>
            {topic.summary && (
              <p className="mt-1 whitespace-pre-wrap text-secondary">{topic.summary}</p>
            )}
          </li>
        ))}
      </ol>
    </article>
  );
}
