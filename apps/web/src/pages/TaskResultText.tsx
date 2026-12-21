import { ContentTab, ContentTabs } from "../components/ui/content-tabs";
import { Button } from "../components/ui/button";
import { Fragment, useMemo, useRef, useState } from "react";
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
  const body = useRef<HTMLParagraphElement>(null);
  const [position, setPosition] = useState(0);
  const differences = blocks?.filter((block) => block.old.length || block.added.length) ?? [];
  const active = differences[position];
  const move = (step: number) => {
    const next = (position + step + differences.length) % differences.length;
    setPosition(next);
    body.current?.querySelectorAll("[data-change]")[next]?.scrollIntoView({ block: "center" });
  };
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
      {current === "差异对比" && differences.length > 0 && (
        <div className="sticky top-0 z-10 mb-3 flex flex-wrap items-center justify-between gap-1 border-y border-border bg-surface py-1 text-xs text-secondary">
          <span role="status" className="tabular-nums">
            差异 {position + 1} / {differences.length}
          </span>
          <div className="flex items-center gap-1">
            {differences.length > 1 && (
              <Button size="compact" variant="ghost" onClick={() => move(-1)}>
                上一处
              </Button>
            )}
            <Button size="compact" variant="ghost" className="text-accent" onClick={() => move(1)}>
              {differences.length > 1 ? "下一处" : "定位差异"}
            </Button>
          </div>
        </div>
      )}
      <p
        ref={body}
        aria-label={current === "校对后" ? label : current}
        className="whitespace-pre-wrap break-words text-[15px] leading-7 text-ink"
      >
        {current === "原文"
          ? source
          : blocks
            ? blocks.map((block, index) => {
                const { old, added, common } = block;
                return (
                  <Fragment key={index}>
                    <span
                      data-change={old.length || added.length ? "" : undefined}
                      className={
                        current === "差异对比" && active === block
                          ? "rounded-sm outline outline-2 outline-offset-2 outline-accent"
                          : undefined
                      }
                    >
                      {old.length > 0 && current === "差异对比" && (
                        <del className="rounded-sm bg-danger/10 text-danger">{old.join("")}</del>
                      )}
                      {added.length > 0 && (
                        <ins className="rounded-sm bg-success/10 text-success no-underline">
                          {added.join("")}
                        </ins>
                      )}
                    </span>
                    {common.join("")}
                  </Fragment>
                );
              })
            : text || "结果正文为空"}
        {blocks && !copy && "正文为空"}
      </p>
      <ManualCopy text={manual} close={() => setManual(null)} />
    </div>
  );
}
