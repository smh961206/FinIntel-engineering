import { isComposingKey } from "../lib/isComposingKey";
import {
  FileText,
  ArrowDown,
  ArrowUp,
  CodeXml,
  Expand,
  ListOrdered,
  Search,
  Undo2,
  X,
} from "lucide-react";
import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { CopyValue } from "../components/CopyValue";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "../components/ui/dialog";
import { Input } from "../components/ui/input";
import { useTabState } from "../stores/tabState";
import type { PromptPositionKey } from "./usePromptPosition";
import { PromptSource } from "./PromptSource";

function occurrences(body: string, query: string) {
  const matches: number[] = [];
  if (query) {
    let at = body.indexOf(query);
    while (at >= 0) {
      matches.push(at);
      at = body.indexOf(query, at + query.length);
    }
  }
  return matches;
}

export function PromptTextEditor({
  title,
  position,
  value,
  onChange,
  disabled,
  focused,
  children,
  feedback,
}: {
  title: string;
  position?: PromptPositionKey;
  value: string;
  onChange: (body: string) => void;
  disabled: boolean;
  focused: boolean;
  children?: ReactNode;
  feedback: ReactNode;
}) {
  const [numbers, setNumbers] = useTabState("prompt-lines", true);
  const [syntax, setSyntax] = useTabState("prompt-syntax", true);
  const [large, setLarge] = useState(false);
  const [search, setSearch] = useState(false);
  const [query, setQuery] = useState("");
  const [replacement, setReplacement] = useState("");
  const [offset, setOffset] = useState(0);
  const [undo, setUndo] = useState<{ before: string; after: string } | null>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const find = useRef<HTMLInputElement>(null);
  const selection = useRef<{
    start: number;
    end: number;
    direction: HTMLTextAreaElement["selectionDirection"];
    scroll: number | null;
  } | null>(null);
  const matches = useMemo(() => occurrences(value, search ? query : ""), [value, search, query]);
  const index = Math.max(
    0,
    matches.findIndex((at) => at >= offset),
  );
  const start = matches[index] ?? -1;
  const changeSize = replacement.length - query.length;
  const tooLong = value.length + matches.length * changeSize > 100000;

  function resize(open: boolean) {
    const el = field.current;
    if (el)
      selection.current = {
        start: el.selectionStart,
        end: el.selectionEnd,
        direction: el.selectionDirection,
        scroll: position ? null : el.scrollTop,
      };
    setLarge(open);
  }
  function restoreSelection() {
    const el = field.current;
    const previous = selection.current;
    if (!el || !previous) return;
    el.focus({ preventScroll: true });
    el.setSelectionRange(previous.start, previous.end, previous.direction);
    if (previous.scroll !== null) el.scrollTop = previous.scroll;
    selection.current = null;
  }
  useLayoutEffect(() => {
    if (!large) restoreSelection();
  }, [large]);

  function showSearch() {
    const el = field.current;
    if (el) {
      const selected = el.value.slice(el.selectionStart, el.selectionEnd);
      if (selected && !selected.includes("\n")) setQuery(selected);
      setOffset(el.selectionStart);
    }
    setSearch(true);
    find.current?.select();
  }

  function closeSearch() {
    setSearch(false);
    field.current?.focus();
    if (start >= 0) field.current?.setSelectionRange(start, start + query.length);
  }

  function move(direction: number) {
    if (matches.length)
      setOffset(matches[(index + direction + matches.length) % matches.length] ?? 0);
  }

  function replace(all: boolean) {
    if (disabled || start < 0 || value.length + (all ? matches.length : 1) * changeSize > 100000)
      return;
    const after = all
      ? value.split(query).join(replacement)
      : value.slice(0, start) + replacement + value.slice(start + query.length);
    if (after !== value) {
      setUndo({ before: value, after });
      onChange(after);
    }
    setOffset(all ? 0 : start + replacement.length);
  }

  const editor = (
    <div
      className="prompt-edit-area space-y-2"
      onKeyDown={(event) => {
        if (isComposingKey(event.nativeEvent)) return;
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "f" && !event.altKey) {
          event.preventDefault();
          showSearch();
        } else if (search && event.key === "Escape") {
          event.preventDefault();
          closeSearch();
        }
      }}
    >
      <div className="prompt-tools space-y-1 bg-surface">
        <div className="flex flex-wrap items-center justify-between gap-1">
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium">模板正文</span>
            <span className="text-xs tabular-nums text-secondary">
              {value.length.toLocaleString("zh-CN")} / 100,000
            </span>
          </div>
          <div className="flex items-center gap-0.5" role="group" aria-label="正文工具">
            <Button
              size="iconCompact"
              variant="ghost"
              title="行号"
              aria-label="行号"
              aria-pressed={numbers}
              className="aria-pressed:bg-accent-soft aria-pressed:text-accent"
              onClick={() => setNumbers(!numbers)}
            >
              <ListOrdered />
            </Button>
            <Button
              size="iconCompact"
              variant="ghost"
              title="Markdown 高亮"
              aria-label="Markdown 高亮"
              aria-pressed={syntax}
              className="aria-pressed:bg-accent-soft aria-pressed:text-accent"
              onClick={() => setSyntax(!syntax)}
            >
              <CodeXml />
            </Button>
            <Button
              size="iconCompact"
              variant="ghost"
              title="查找替换（Ctrl / ⌘ + F）"
              aria-label="查找替换"
              aria-expanded={search}
              aria-keyshortcuts="Control+f Meta+f"
              onClick={search ? closeSearch : showSearch}
            >
              <Search />
            </Button>
            <CopyValue compact label="模板正文" value={value} />
            {!large && (
              <Button
                size="iconCompact"
                variant="ghost"
                title="放大正文"
                aria-label="放大正文"
                onClick={() => resize(true)}
              >
                <Expand />
              </Button>
            )}
          </div>
        </div>
        {search && (
          <div
            role="search"
            aria-label="正文查找替换"
            className="space-y-1.5 rounded-md bg-surface-muted p-2 text-xs"
          >
            <div className="flex flex-wrap items-center gap-1">
              <Input
                ref={find}
                autoFocus
                aria-label="查找内容"
                placeholder="查找（区分大小写）"
                value={query}
                className="h-8 min-w-24 flex-1"
                onChange={(e) => {
                  setQuery(e.target.value);
                  setOffset(0);
                }}
                onFocus={(e) => e.currentTarget.select()}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !isComposingKey(e.nativeEvent)) {
                    e.preventDefault();
                    move(e.shiftKey ? -1 : 1);
                  }
                }}
              />
              <span role="status" className="px-1 tabular-nums text-secondary">
                {matches.length ? `${index + 1} / ${matches.length}` : query ? "未找到" : ""}
              </span>
              <div className="ml-auto flex">
                <Button
                  size="iconCompact"
                  variant="ghost"
                  title="上一个（Shift + Enter）"
                  aria-label="上一个匹配"
                  disabled={start < 0}
                  onClick={() => move(-1)}
                >
                  <ArrowUp />
                </Button>
                <Button
                  size="iconCompact"
                  variant="ghost"
                  title="下一个（Enter）"
                  aria-label="下一个匹配"
                  disabled={start < 0}
                  onClick={() => move(1)}
                >
                  <ArrowDown />
                </Button>
                <Button
                  size="iconCompact"
                  variant="ghost"
                  title="关闭查找"
                  aria-label="关闭查找"
                  onClick={closeSearch}
                >
                  <X />
                </Button>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-1">
              <Input
                aria-label="替换内容"
                placeholder="替换为（留空删除）"
                value={replacement}
                className="h-8 min-w-24 flex-1"
                onChange={(e) => setReplacement(e.target.value)}
              />
              <div className="ml-auto flex gap-1">
                {undo?.after === value && (
                  <Button
                    size="iconCompact"
                    variant="ghost"
                    disabled={disabled}
                    aria-label="撤销替换"
                    title="撤销替换"
                    onClick={() => {
                      onChange(undo.before);
                      setUndo(null);
                      setOffset(0);
                    }}
                  >
                    <Undo2 />
                  </Button>
                )}
                <Button
                  size="compact"
                  disabled={disabled || start < 0 || value.length + changeSize > 100000}
                  onClick={() => replace(false)}
                >
                  替换
                </Button>
                <Button
                  size="compact"
                  disabled={disabled || start < 0 || tooLong}
                  onClick={() => replace(true)}
                >
                  全部替换
                </Button>
              </div>
            </div>
            {tooLong && (
              <p role="alert" className="text-warning">
                全部替换将超过 100,000 字符。
              </p>
            )}
          </div>
        )}
      </div>
      <PromptSource
        input={field}
        position={position}
        value={value}
        onChange={(text) => {
          setUndo(null);
          onChange(text);
        }}
        disabled={disabled}
        numbers={numbers}
        syntax={syntax}
        start={start}
        length={query.length}
        height={
          large
            ? search
              ? "h-[calc(86dvh-20rem)]"
              : "h-[calc(86dvh-14rem)]"
            : search
              ? "min-h-28 h-[18dvh] sm:min-h-48 sm:h-[36dvh]"
              : focused
                ? "h-[60dvh]"
                : "min-h-64 h-[42dvh] lg:h-[min(48dvh,calc(100dvh-514px))]"
        }
      />
      {children}
    </div>
  );

  if (!large)
    return (
      <>
        {feedback}
        {editor}
      </>
    );
  return (
    <Dialog open onOpenChange={resize}>
      <DialogContent
        variant="detail"
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          restoreSelection();
        }}
        onCloseAutoFocus={(e) => e.preventDefault()}
        onEscapeKeyDown={(e) => {
          if (search) {
            e.preventDefault();
            closeSearch();
          }
        }}
      >
        <DialogHeader>
          <DialogTitle icon={FileText}>{title}</DialogTitle>
          <DialogDescription>关闭后保留当前修改，保存草稿后才会生成新版本。</DialogDescription>
        </DialogHeader>
        <DialogBody className="py-0">
          {feedback}
          {editor}
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
