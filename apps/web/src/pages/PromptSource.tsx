import { useLayoutEffect, useMemo, useRef, type ReactNode, type RefObject } from "react";
import { usePromptPosition, type PromptPositionKey } from "./usePromptPosition";
import { cn } from "../lib/utils";
import "./promptSource.css";

const inlineTokens = /`[^`\n]+`|\{\{[^{}\n]+\}\}|\*\*[^*\n]+\*\*|"[^"\n]+"(?=\s*:)/g;

function highlight(text: string) {
  const parts: ReactNode[] = [];
  let from = 0;
  for (const match of text.matchAll(inlineTokens)) {
    const token = match[0];
    parts.push(text.slice(from, match.index));
    const color = token.startsWith("`")
      ? "rounded bg-accent-soft text-accent"
      : token.startsWith("{{")
        ? "text-warning"
        : token.startsWith('"')
          ? "text-success"
          : "text-accent";
    parts.push(
      <span key={match.index} className={color}>
        {token}
      </span>,
    );
    from = match.index + token.length;
  }
  parts.push(text.slice(from));
  return parts;
}

function renderLines(text: string, start: number, length: number, syntax: boolean) {
  let offset = 0;
  let fence = false;
  return text.split("\n").map((line, index) => {
    const local = start - offset;
    offset += line.length + 1;
    const delimiter = /^ {0,3}```/.test(line);
    const code = fence || delimiter;
    if (delimiter) fence = !fence;
    const color = code
      ? "text-success"
      : /^#{1,6}\s/.test(line)
        ? "text-accent"
        : /^>/.test(line)
          ? "text-secondary"
          : "";
    const paint = syntax && !code ? highlight : (part: string) => part;
    return (
      <div key={index} data-line={index + 1} className={syntax ? color : ""}>
        {local >= 0 && local < line.length ? (
          <>
            {paint(line.slice(0, local))}
            <mark>{line.slice(local, local + length)}</mark>
            {paint(line.slice(local + length))}
          </>
        ) : (
          paint(line)
        )}
      </div>
    );
  });
}

export function PromptSource({
  input,
  position,
  value,
  disabled,
  onChange,
  numbers,
  syntax,
  start,
  length,
  height,
}: {
  input: RefObject<HTMLTextAreaElement | null>;
  position: PromptPositionKey | undefined;
  value: string;
  disabled: boolean;
  onChange: (text: string) => void;
  numbers: boolean;
  syntax: boolean;
  start: number;
  length: number;
  height: string;
}) {
  const mirror = useRef<HTMLDivElement>(null);
  usePromptPosition(input, mirror, position);
  // 装饰层只渲染文本和固定标签。输入、光标、选区和输入法都由原生文本框处理。
  const lines = useMemo(
    () => (numbers || syntax || start >= 0 ? renderLines(value, start, length, syntax) : null),
    [value, start, length, syntax, numbers],
  );

  useLayoutEffect(() => {
    const field = input.current;
    const layer = mirror.current;
    if (!field || !layer) return;
    layer.scrollTop = field.scrollTop;
    const match = layer.querySelector("mark");
    if (!match) return;
    const target = match.getBoundingClientRect();
    const frame = field.getBoundingClientRect();
    if (target.top < frame.top || target.bottom > frame.bottom) {
      field.scrollBy(0, target.top - frame.top - field.clientHeight / 2);
      layer.scrollTop = field.scrollTop;
    }
    // 工作区和放大弹窗各自滚动。固定工具栏和保存区也会遮挡可视区域。
    const viewport = field.closest<HTMLElement>('[data-dialog-section="body"], #app-workspace');
    const container = field.closest(".prompt-edit-area");
    const tools = container?.querySelector(".prompt-tools");
    const save = container?.querySelector(".prompt-save");
    if (!viewport || !tools) return;
    const bounds = viewport.getBoundingClientRect();
    const top = Math.max(bounds.top, tools.getBoundingClientRect().bottom) + 8;
    const bottom = Math.min(bounds.bottom, save?.getBoundingClientRect().top ?? bounds.bottom) - 8;
    const hit = match.getBoundingClientRect();
    if (hit.top < top) viewport.scrollBy(0, hit.top - top);
    else if (hit.bottom > bottom) viewport.scrollBy(0, hit.bottom - bottom);
  }, [input, lines]);

  return (
    <div
      className={cn(
        "prompt-source min-h-48 resize-y overflow-hidden rounded-md border border-border bg-surface focus-within:border-accent focus-within:ring-2 focus-within:ring-accent/15",
        height,
      )}
      data-numbers={numbers}
      data-painted={syntax || start >= 0}
    >
      {lines && (
        <div ref={mirror} aria-hidden="true" className="prompt-mirror">
          {lines}
        </div>
      )}
      <textarea
        aria-label="模板正文"
        ref={input}
        disabled={disabled}
        spellCheck={false}
        value={value}
        maxLength={100000}
        onScroll={(event) => {
          if (mirror.current) mirror.current.scrollTop = event.currentTarget.scrollTop;
        }}
        onChange={(event) => onChange(event.target.value)}
      />
    </div>
  );
}
