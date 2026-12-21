import { useMemo, useState } from "react";

import { changes } from "../lib/textChanges";

function compare(before: string, after: string) {
  let oldLine = 0,
    newLine = 0;
  return changes(before.split("\n"), after.split("\n")).flatMap(({ old, added, common }) => {
    const inline =
      old.length === 1 && added.length === 1
        ? changes(Array.from(old[0] ?? ""), Array.from(added[0] ?? ""))
        : null;
    return [
      ...old.map((text) => ({
        kind: "old" as const,
        text,
        inline,
        oldLine: ++oldLine,
        newLine: null,
      })),
      ...added.map((text) => ({
        kind: "added" as const,
        text,
        inline,
        oldLine: null,
        newLine: ++newLine,
      })),
      ...common.map((text) => ({
        kind: "common" as const,
        text,
        inline: null,
        oldLine: ++oldLine,
        newLine: ++newLine,
      })),
    ];
  });
}

export function PromptDiff({ before, after }: { before: string; after: string }) {
  const [onlyChanges, setOnlyChanges] = useState(true);
  const lines = useMemo(() => compare(before, after), [before, after]);
  if (before === after)
    return (
      <p
        role="status"
        className="rounded-md bg-surface-muted p-5 text-center text-sm text-secondary"
      >
        两个版本的正文相同。可切换对比基准或从版本历史选择其他版本。
      </p>
    );
  return (
    <div className="overflow-hidden rounded-md border border-border">
      <div className="flex flex-wrap items-center gap-3 border-b border-border bg-surface-muted px-3 py-2 text-xs">
        <span className="font-medium text-success">
          + 新增 {lines.filter((line) => line.kind === "added").length} 行
        </span>
        <span className="font-medium text-danger">
          − 删除 {lines.filter((line) => line.kind === "old").length} 行
        </span>
        <label className="ml-auto flex cursor-pointer items-center gap-2">
          <input
            type="checkbox"
            checked={onlyChanges}
            onChange={(event) => setOnlyChanges(event.target.checked)}
          />
          只看变更
        </label>
      </div>
      <div className="max-h-[540px] overflow-auto py-2 text-sm leading-6">
        {lines.map(({ kind, text, inline, oldLine, newLine }, index) => {
          if (kind === "common" && onlyChanges) return null;
          const Tag = kind === "old" ? "del" : "ins";
          const content = inline ? (
            inline.map((part, i) => (
              <span key={i}>
                {part[kind === "old" ? "old" : "added"].length > 0 && (
                  <Tag className={kind === "old" ? "bg-danger/20" : "bg-success/20"}>
                    {part[kind === "old" ? "old" : "added"].join("")}
                  </Tag>
                )}
                {part.common.join("")}
              </span>
            ))
          ) : kind === "common" ? (
            text
          ) : (
            <Tag>{text}</Tag>
          );
          return (
            <div
              key={index}
              className={
                kind === "old"
                  ? "bg-danger/10 text-danger"
                  : kind === "added"
                    ? "bg-success/10 text-success"
                    : "text-secondary"
              }
            >
              <div className="flex min-h-6 gap-1 px-2">
                <span className="mr-1 flex shrink-0 select-none gap-1 border-r border-border pr-1 font-mono text-xs leading-6 tabular-nums text-secondary">
                  <span title="基准行号" className="min-w-[4ch] text-right">
                    {oldLine}
                  </span>
                  <span title="当前行号" className="min-w-[4ch] text-right">
                    {newLine}
                  </span>
                </span>
                <span aria-hidden="true" className="w-4 shrink-0 select-none font-mono font-bold">
                  {kind === "old" ? "−" : kind === "added" ? "+" : ""}
                </span>
                <div className="min-w-0 whitespace-pre-wrap [overflow-wrap:anywhere]">
                  {content}
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
