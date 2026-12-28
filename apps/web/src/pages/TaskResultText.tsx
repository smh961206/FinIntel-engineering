import { ContentTab, ContentTabs } from "../components/ui/content-tabs";
import { Button } from "../components/ui/button";
import { Fragment, useMemo, useRef, useState } from "react";
import { FileCheck2, FileText, GitCompareArrows } from "lucide-react";
import { PanelHeading } from "../components/PanelHeader";
import type { ApiSchemas } from "../api/client";
import { CopyValue, ManualCopy } from "../components/CopyValue";
import { CorrectionFocus, CorrectionVersions } from "./TaskCorrectionCompare";
import { compareCorrection } from "./taskCorrectionChanges";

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
  const comparison = useMemo(() => compareCorrection(result), [result]);
  const blocks = comparison?.blocks;
  const [view, setView] = useState<View>(
    result.correction_versions && comparison ? "差异对比" : "校对后",
  );
  const [focused, setFocused] = useState(!!result.correction_versions);
  const [manual, setManual] = useState<string | null>(null);
  const current = blocks ? view : "校对后";
  const body = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState(0);
  const differences = comparison?.differences ?? [];
  const index = position < differences.length ? position : 0;
  const active = differences[index]?.block;
  const move = (step: number) => {
    const next = (index + step + differences.length) % differences.length;
    setPosition(next);
    const target = focused ? body.current : body.current?.querySelectorAll("[data-change]")[next];
    target?.scrollIntoView({ block: "center" });
  };
  const copy =
    current === "原文"
      ? (source ?? "")
      : current === "差异对比"
        ? `原文\n${source}\n\n校对后\n${text}`
        : text;
  return (
    <div className="min-w-0">
      <CorrectionVersions result={result} />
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
          <ContentTabs aria-label="对比范围">
            <ContentTab active={focused} onClick={() => setFocused(true)} className="px-2 text-xs">
              只看修改
            </ContentTab>
            <ContentTab
              active={!focused}
              onClick={() => setFocused(false)}
              className="px-2 text-xs"
            >
              全文
            </ContentTab>
          </ContentTabs>
          <span role="status" className="tabular-nums">
            差异 {index + 1} / {differences.length}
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
      <div ref={body} tabIndex={-1} className="rounded-lg">
        {current === "差异对比" && focused && comparison ? (
          <CorrectionFocus comparison={comparison} position={index} />
        ) : (
          <p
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
                        {current === "差异对比" && (old.length > 0 || added.length > 0) ? (
                          <button
                            type="button"
                            data-change=""
                            title="查看此处修改"
                            className={`inline max-w-full whitespace-pre-wrap break-words rounded-sm text-left align-baseline hover:bg-accent-soft ${active === block ? "outline outline-2 outline-offset-2 outline-accent" : ""}`}
                            onClick={() => {
                              setPosition(differences.findIndex((item) => item.block === block));
                              setFocused(true);
                              body.current?.focus({ preventScroll: true });
                              body.current?.scrollIntoView({ block: "center" });
                            }}
                          >
                            <span className="sr-only">查看修改</span>
                            {old.length > 0 && (
                              <del className="rounded-sm bg-danger/10 text-danger">
                                {old.join("")}
                              </del>
                            )}
                            {added.length > 0 && (
                              <ins className="rounded-sm bg-success/10 text-success underline underline-offset-4">
                                {added.join("")}
                              </ins>
                            )}
                          </button>
                        ) : (
                          added.length > 0 && (
                            <ins className="rounded-sm bg-success/10 text-success no-underline">
                              {added.join("")}
                            </ins>
                          )
                        )}
                        {common.join("")}
                      </Fragment>
                    );
                  })
                : text || "结果正文为空"}
            {blocks && !copy && "正文为空"}
          </p>
        )}
      </div>
      <ManualCopy text={manual} close={() => setManual(null)} />
    </div>
  );
}
