import { ArrowDown, ArrowUp, Columns2, Expand, Rows2 } from "lucide-react";
import { Fragment, useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "../components/ui/dialog";
import { changes } from "../lib/textChanges";
import { cn } from "../lib/utils";
import { useTabState } from "../stores/tabState";

type Inline = ReturnType<typeof changes>;
type Side = "old" | "added";

// 先按行划分连续差异。行数相等时再对齐字词，限制整次比较的字符级计算量。
function compare(before: string, after: string) {
  let removed = 0,
    added = 0,
    unchanged = 0,
    count = 0;
  let budget = 1_000_000;
  const blocks = changes(before.split("\n"), after.split("\n")).map((block) => {
    const left = removed + unchanged + 1;
    const right = added + unchanged + 1;
    const number = block.old.length || block.added.length ? ++count : 0;
    const inline: (Inline | null)[] = [];
    if (block.old.length === block.added.length) {
      block.old.forEach((text, i) => {
        const next = block.added[i] ?? "";
        // changes 先剔除公共首尾，单次矩阵最多 50 万格。长段落的小修改仍可定位。
        const cost = Math.min(500_000, (text.length + 1) * (next.length + 1));
        if (cost <= budget && text && next) {
          budget -= cost;
          inline.push(changes(Array.from(text), Array.from(next)));
        } else inline.push(null);
      });
    }
    removed += block.old.length;
    added += block.added.length;
    unchanged += block.common.length;
    return { ...block, left, right, number, inline };
  });
  return { blocks, count, added, removed };
}

type Comparison = ReturnType<typeof compare>;
type Block = Comparison["blocks"][number];

function lineContent(text: string, side: Side | null, inline?: Inline | null) {
  if (!side) return text;
  const Tag = side === "old" ? "del" : "ins";
  if (!text)
    return (
      <Tag className="opacity-70" title="空行">
        ↵
      </Tag>
    );
  if (!inline) return <Tag className="no-underline">{text}</Tag>;
  return inline.map((part, i) => (
    <Fragment key={i}>
      {part[side].length > 0 && (
        <Tag
          className={
            side === "old" ? "rounded-sm bg-danger/20" : "rounded-sm bg-success/20 no-underline"
          }
        >
          {part[side].join("")}
        </Tag>
      )}
      {part.common.join("")}
    </Fragment>
  ));
}

function Line({
  text,
  left,
  right,
  side,
  inline,
  split,
}: {
  text: string;
  left?: number;
  right?: number;
  side: Side | null;
  inline?: Inline | null | undefined;
  split: boolean;
}) {
  return (
    <div
      className={cn(
        "flex min-h-6 min-w-0 gap-1 px-1.5",
        side === "old"
          ? "bg-danger/10 text-danger"
          : side === "added"
            ? "bg-success/10 text-success"
            : "text-secondary",
      )}
    >
      <span className="flex shrink-0 select-none gap-1 border-r border-border pr-1 font-mono text-xs leading-6 tabular-nums text-secondary">
        {(!split || left !== undefined) && (
          <span title="基准行号" className="min-w-[3ch] text-right">
            {left}
          </span>
        )}
        {(!split || right !== undefined) && (
          <span title="当前行号" className="min-w-[3ch] text-right">
            {right}
          </span>
        )}
      </span>
      <span aria-hidden="true" className="w-3 shrink-0 select-none font-mono font-semibold">
        {side === "old" ? "−" : side ? "+" : ""}
      </span>
      <div
        className={cn(
          "min-w-0 whitespace-pre-wrap [overflow-wrap:anywhere]",
          inline && "text-ink [&_ins]:text-success [&_del]:text-danger",
        )}
      >
        {lineContent(text, side, inline)}
      </div>
    </div>
  );
}

const pair = "grid grid-cols-2 divide-x divide-border";

function ChangedLines({ block, split }: { block: Block; split: boolean }) {
  function cell(side: Side, i: number) {
    const text = block[side][i];
    if (text === undefined) return <div aria-hidden="true" className="bg-surface-muted/60" />;
    const line = side === "old" ? { left: block.left + i } : { right: block.right + i };
    return <Line {...line} side={side} text={text} inline={block.inline[i]} split={split} />;
  }
  if (!split)
    return (["old", "added"] as const).map((side) =>
      block[side].map((_, i) => <Fragment key={`${side}${i}`}>{cell(side, i)}</Fragment>),
    );
  return Array.from({ length: Math.max(block.old.length, block.added.length) }, (_, i) => (
    <div key={i} className={pair}>
      {cell("old", i)}
      {cell("added", i)}
    </div>
  ));
}

function DiffBody({
  data,
  split,
  onlyChanges,
  current,
  large,
}: {
  data: Comparison;
  split: boolean;
  onlyChanges: boolean;
  current: number;
  large: boolean;
}) {
  const viewport = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const box = viewport.current;
    const target = box?.querySelector<HTMLElement>('[aria-current="true"]');
    if (box && target) box.scrollTop = Math.max(0, target.offsetTop - (onlyChanges ? 0 : 48));
  }, [current, split, onlyChanges, data]);
  return (
    <div
      ref={viewport}
      role="region"
      aria-label="正文差异"
      tabIndex={0}
      className={cn(
        "relative overflow-auto overscroll-contain text-sm leading-6",
        large ? "max-h-[60dvh]" : "max-h-[min(48dvh,540px)]",
      )}
    >
      {data.blocks.map((block, index) => (
        <Fragment key={index}>
          {block.number > 0 && (
            <div
              aria-current={block.number === current}
              data-change={block.number}
              className={cn(
                "border-l-2",
                block.number === current ? "border-accent" : "border-transparent",
              )}
            >
              <ChangedLines block={block} split={split} />
            </div>
          )}
          {onlyChanges &&
            block.common.length > 0 &&
            block.number > 0 &&
            block.number < data.count && (
              <div className="bg-surface-muted px-2 text-center text-xs leading-6 text-secondary">
                省略 {block.common.length} 行未变内容
              </div>
            )}
          {!onlyChanges &&
            block.common.map((text, i) => {
              const left = block.left + block.old.length + i;
              const right = block.right + block.added.length + i;
              return split ? (
                <div key={i} className={cn(pair, "border-l-2 border-transparent")}>
                  <Line text={text} left={left} side={null} split />
                  <Line text={text} right={right} side={null} split />
                </div>
              ) : (
                <div key={i} className="border-l-2 border-transparent">
                  <Line text={text} left={left} right={right} side={null} split={false} />
                </div>
              );
            })}
        </Fragment>
      ))}
    </div>
  );
}

export function PromptDiff({
  before,
  after,
  beforeLabel = "基准版本",
  afterLabel = "当前版本",
  title = "版本对比",
}: {
  before: string;
  after: string;
  beforeLabel?: string;
  afterLabel?: string;
  title?: string;
}) {
  const [onlyChanges, setOnlyChanges] = useTabState("prompt.diff.only", true);
  const [layout, setLayout] = useTabState<"split" | "unified" | null>("prompt.diff.layout", null);
  const [large, setLarge] = useState(false);
  const [wide, setWide] = useState(false);
  const measure = useCallback((element: HTMLDivElement | null) => {
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setWide(entry.contentRect.width >= 560);
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const [position, setPosition] = useState(1);
  const trigger = useRef<HTMLButtonElement>(null);
  const data = useMemo(() => compare(before, after), [before, after]);
  const current = Math.min(position, data.count);
  const split = layout === null ? wide : layout === "split";
  function move(step: number) {
    setPosition(((current - 1 + step + data.count) % data.count) + 1);
  }
  if (!data.count)
    return (
      <p
        role="status"
        className="rounded-md bg-surface-muted p-5 text-center text-sm text-secondary"
      >
        两个版本的正文相同。可切换对比基准或从版本历史选择其他版本。
      </p>
    );
  const content = (
    <div
      className="min-w-0 overflow-hidden rounded-md border border-border"
      ref={measure}
      onKeyDown={(event) => {
        if (event.key === "F7" && data.count > 1) {
          event.preventDefault();
          move(event.shiftKey ? -1 : 1);
        }
      }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-2 py-2 text-xs">
        <div
          role="group"
          aria-label="对比布局"
          className="inline-flex rounded-md bg-surface-muted p-0.5"
        >
          <Button
            size="compact"
            variant="ghost"
            aria-pressed={!split}
            onClick={() => setLayout("unified")}
            className="h-7 gap-1 px-2 aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm"
          >
            <Rows2 /> 统一
          </Button>
          <Button
            size="compact"
            variant="ghost"
            aria-pressed={split}
            onClick={() => setLayout("split")}
            className="h-7 gap-1 px-2 aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm"
          >
            <Columns2 /> 双栏
          </Button>
        </div>
        <label className="flex min-h-8 cursor-pointer items-center gap-1.5">
          <input
            type="checkbox"
            className="accent-accent"
            checked={onlyChanges}
            onChange={(e) => setOnlyChanges(e.target.checked)}
          />
          只看变更
        </label>
        <div className="ml-auto flex items-center gap-1">
          <Button
            size="iconCompact"
            variant="ghost"
            aria-label="上一处变更"
            aria-keyshortcuts="Shift+F7"
            title="上一处变更（Shift + F7）"
            disabled={data.count < 2}
            onClick={() => move(-1)}
          >
            <ArrowUp />
          </Button>
          <div className="relative rounded-sm focus-within:ring-2 focus-within:ring-accent">
            <span
              role="status"
              className={cn(
                "tabular-nums",
                data.count > 1 && "border-b border-dotted border-secondary",
              )}
            >
              {current} / {data.count} 处
            </span>
            {data.count > 1 && (
              <select
                aria-label="跳到变更"
                title="跳到指定变更"
                className="absolute inset-0 w-full cursor-pointer opacity-0"
                value={current}
                onChange={(event) => setPosition(Number(event.target.value))}
              >
                {data.blocks.map(
                  (block) =>
                    block.number > 0 && (
                      <option key={block.number} value={block.number}>
                        第 {block.number} 处 ·{" "}
                        {block.added.length
                          ? `当前第 ${block.right} 行`
                          : `基准第 ${block.left} 行`}{" "}
                        · {(block.added[0] ?? block.old[0])?.trim().slice(0, 22) || "空行"}
                      </option>
                    ),
                )}
              </select>
            )}
          </div>
          <Button
            size="iconCompact"
            variant="ghost"
            aria-label="下一处变更"
            aria-keyshortcuts="F7"
            title="下一处变更（F7）"
            disabled={data.count < 2}
            onClick={() => move(1)}
          >
            <ArrowDown />
          </Button>
          {!large && (
            <Button
              ref={trigger}
              size="iconCompact"
              variant="ghost"
              title="放大对比"
              aria-label="放大对比"
              onClick={() => setLarge(true)}
            >
              <Expand />
            </Button>
          )}
        </div>
      </div>
      <div
        className={cn(
          "border-b border-border bg-surface-muted text-xs",
          split ? pair : "flex flex-wrap gap-x-1",
        )}
      >
        <div className="flex flex-wrap items-center gap-x-2 px-2 py-1.5">
          <span className="font-medium">{beforeLabel}</span>
          <span className="text-danger">− 删除 {data.removed} 行</span>
        </div>
        <div className="flex flex-wrap items-center gap-x-2 px-2 py-1.5">
          <span className="font-medium">{afterLabel}</span>
          <span className="text-success">+ 新增 {data.added} 行</span>
        </div>
      </div>
      <DiffBody
        data={data}
        split={split}
        onlyChanges={onlyChanges}
        current={current}
        large={large}
      />
    </div>
  );
  if (!large) return content;
  return (
    <Dialog open onOpenChange={setLarge}>
      <DialogContent
        variant="detail"
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          trigger.current?.focus({ preventScroll: true });
        }}
      >
        <DialogHeader>
          <DialogTitle>{title} · 正文对比</DialogTitle>
          <DialogDescription>按 F7 查看下一处变更，Shift + F7 返回上一处。</DialogDescription>
        </DialogHeader>
        <DialogBody>{content}</DialogBody>
      </DialogContent>
    </Dialog>
  );
}
