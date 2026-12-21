import { Fragment, useMemo, useState } from "react";
import type { ApiSchemas } from "../api/client";
import { CopyValue, ManualCopy } from "../components/CopyValue";
import { changes } from "../lib/textChanges";

type View = "校对后" | "原文" | "差异对比";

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
          <div
            role="group"
            aria-label="逐字稿视图"
            className="flex rounded-lg bg-surface-muted p-1"
          >
            {(["校对后", "原文", "差异对比"] as const).map((option) => (
              <button
                key={option}
                type="button"
                aria-pressed={option === current}
                className="rounded-md px-2.5 py-1.5 font-medium text-secondary hover:text-ink aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm"
                onClick={() => setView(option)}
              >
                {option}
              </button>
            ))}
          </div>
        ) : (
          <h3 className="font-medium text-secondary">{label}</h3>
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
