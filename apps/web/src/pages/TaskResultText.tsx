import { ContentTab, ContentTabs } from "../components/ui/content-tabs";
import { Fragment, useMemo, useState } from "react";
import { FileCheck2, FileText, GitCompareArrows } from "lucide-react";
import { PanelHeading } from "../components/PanelHeader";
import type { ApiSchemas } from "../api/client";
import { CopyValue, ManualCopy } from "../components/CopyValue";
import { changes } from "../lib/textChanges";

const views = [
  ["校对后", FileCheck2],
  ["原文", FileText],
  ["差异对比", GitCompareArrows],
] as const;
type View = (typeof views)[number][0];

export function TaskResultText({
  result,
  label,
}: {
  result: ApiSchemas["TaskResultDetail"];
  label: string;
}) {
  const { text, source_text: source } = result;
  const [view, setView] = useState<View>("校对后");
  const [manual, setManual] = useState<string | null>(null);
  const blocks = useMemo(
    () =>
      source !== null && source !== text ? changes(Array.from(source), Array.from(text)) : null,
    [source, text],
  );
  const current = blocks ? view : "校对后";
  const copy =
    current === "原文"
      ? (source ?? "")
      : current === "差异对比"
        ? `原文\n${source}\n\n校对后\n${text}`
        : text;
  return (
    <div className="min-w-0">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2 text-xs">
        {blocks ? (
          <ContentTabs aria-label="逐字稿视图">
            {views.map(([option, Icon]) => (
              <ContentTab
                key={option}
                className="gap-1 px-1 text-xs sm:gap-1.5 sm:px-2 sm:text-sm"
                active={option === current}
                onClick={() => setView(option)}
              >
                <Icon aria-hidden />
                {option}
              </ContentTab>
            ))}
          </ContentTabs>
        ) : (
          <PanelHeading as="h3" icon={FileText} className="text-secondary">
            {label}
          </PanelHeading>
        )}
        <CopyValue
          label={current === "校对后" ? label : current === "原文" ? "原文" : "前后文本"}
          value={copy}
          showLabel
          onBlocked={setManual}
        />
      </div>
      <p
        aria-label={current === "校对后" ? label : current}
        className="whitespace-pre-wrap break-words text-[15px] leading-7 text-ink"
      >
        {blocks
          ? blocks.map(({ old, added, common }, index) => (
              <Fragment key={index}>
                {old.length > 0 &&
                  (current === "原文" ? (
                    old.join("")
                  ) : current === "差异对比" ? (
                    <del className="rounded-sm bg-danger/10 text-danger">{old.join("")}</del>
                  ) : null)}
                {added.length > 0 && current !== "原文" && (
                  <ins className="rounded-sm bg-success/10 text-success no-underline">
                    {added.join("")}
                  </ins>
                )}
                {common.join("")}
              </Fragment>
            ))
          : text || "结果正文为空"}
        {blocks && !copy && "正文为空"}
      </p>
      <ManualCopy text={manual} close={() => setManual(null)} />
    </div>
  );
}
