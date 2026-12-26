import {
  createContext,
  useContext,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import { Search, ChevronUp, ChevronDown, ArrowUpToLine, ArrowDownToLine } from "lucide-react";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { keywordPattern } from "./transcriptGroups";

function scrollReading(box: HTMLElement, top: number) {
  box.scrollTop = top;
}
type Panel = RefObject<HTMLElement | null>;
export function ReadingSearch({
  label,
  searchInput,
  search,
  changeSearch,
  clearSearch,
  moveResult,
  current,
  count,
  setComposing,
  children,
}: {
  label: string;
  searchInput: RefObject<HTMLInputElement | null>;
  search: string;
  changeSearch: (value: string) => void;
  clearSearch: () => void;
  moveResult: (delta: number) => void;
  current: number;
  count: number;
  setComposing?: (value: boolean) => void;
  children: ReactNode;
}) {
  const keyword = search.trim();
  const composing = useRef(false);
  function updateComposition(value: boolean) {
    composing.current = value;
    setComposing?.(value);
  }
  return (
    <div className="flex items-center justify-between gap-2">
      <div className="flex min-w-0 flex-1 items-center rounded-lg border border-border bg-surface focus-within:border-accent/60">
        <Search aria-hidden className="ml-2.5 size-4 shrink-0 text-muted" />
        <Input
          ref={searchInput}
          type="search"
          aria-label={`搜索整场${label}`}
          placeholder="请输入关键词"
          className="h-8 min-w-0 flex-1 rounded-none border-0 bg-transparent px-2 text-[13px] focus:ring-0 [&::-webkit-search-cancel-button]:hidden"
          value={search}
          onCompositionStart={() => updateComposition(true)}
          onCompositionEnd={() => updateComposition(false)}
          onBlur={() => updateComposition(false)}
          onChange={(event) => changeSearch(event.target.value)}
          onKeyDown={(event) => {
            if (composing.current || event.nativeEvent.isComposing || !keyword) return;
            if (event.key === "Escape") {
              event.preventDefault();
              clearSearch();
            }
            if (event.key === "Enter") {
              event.preventDefault();
              moveResult(event.shiftKey ? -1 : 1);
            }
          }}
        />
        {keyword && (
          <div className="flex shrink-0 items-center gap-0.5 pr-0.5">
            <span role="status" className="whitespace-nowrap px-1 text-xs tabular-nums text-muted">
              <span className="sr-only">匹配 </span>
              {current} / {count}
              <span className="sr-only"> 处</span>
            </span>
            <Button
              size="iconCompact"
              variant="ghost"
              aria-label="上一处匹配"
              title="上一处匹配（Shift + Enter）"
              disabled={count < 2}
              onClick={() => moveResult(-1)}
            >
              <ChevronUp aria-hidden />
            </Button>
            <Button
              size="iconCompact"
              variant="ghost"
              aria-label="下一处匹配"
              title="下一处匹配（Enter）"
              disabled={count < 2}
              onClick={() => moveResult(1)}
            >
              <ChevronDown aria-hidden />
            </Button>
          </div>
        )}
      </div>
      {search ? (
        <Button
          variant="secondary"
          size="compact"
          aria-label={`清空${label}搜索`}
          onClick={clearSearch}
        >
          取消
        </Button>
      ) : (
        children
      )}{" "}
    </div>
  );
}

const Query = createContext("");
export function ReadingText({ text }: { text: string }) {
  const query = useContext(Query);
  if (!query) return text;
  const parts: ReactNode[] = [];
  let from = 0;
  for (const match of text.matchAll(keywordPattern(query))) {
    parts.push(
      text.slice(from, match.index),
      <mark
        key={match.index}
        data-reading-hit
        className="rounded-sm bg-amber-200 text-zinc-900 data-[current]:bg-orange-400"
      >
        {match[0]}
      </mark>,
    );
    from = match.index + match[0].length;
  }
  return (
    <>
      {parts}
      {text.slice(from)}
    </>
  );
}

export function SearchableReading({
  panel,
  label,
  copy,
  children,
  active,
  revision,
  enabled = true,
}: {
  enabled?: boolean;
  panel: Panel;
  label: string;
  copy: ReactNode;
  children: ReactNode;
  active: boolean;
  revision: unknown;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [composing, setComposing] = useState(false);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [count, setCount] = useState(0);
  const before = useRef<number | null>(null);
  function change(value: string) {
    if (value.trim() && !query.trim()) before.current = panel.current?.scrollTop ?? 0;
    setQuery(value);
    setIndex(0);
  }
  useLayoutEffect(() => {
    const box = panel.current;
    if (!box || !active || !enabled) return;
    if (!query.trim() && !composing) {
      if (before.current !== null) scrollReading(box, before.current);
      before.current = null;
      setCount(0);
      return;
    }
    box.setAttribute("data-searching", "");
    const hits = box.querySelectorAll<HTMLElement>("[data-reading-hit]");
    setCount(hits.length);
    const hit = hits[index];
    if (!hit && index) setIndex(0);
    if (hit && !composing) {
      hit.setAttribute("data-current", "true");
      scrollReading(
        box,
        box.scrollTop +
          hit.getBoundingClientRect().top -
          box.getBoundingClientRect().top -
          box.clientHeight / 3,
      );
    }
    return () => {
      box.removeAttribute("data-searching");
      hit?.removeAttribute("data-current");
    };
  }, [panel, query, index, active, revision, enabled, composing]);
  if (!enabled) return children;
  return (
    <Query.Provider value={query.trim()}>
      <div hidden={!active} className="shrink-0 bg-surface px-4 pt-1 pb-1.5">
        <ReadingSearch
          label={label}
          searchInput={input}
          setComposing={setComposing}
          search={query}
          changeSearch={change}
          clearSearch={() => {
            change("");
            input.current?.focus();
          }}
          moveResult={(d) => {
            if (count) setIndex((i) => (i + d + count) % count);
          }}
          current={count ? index + 1 : 0}
          count={count}
        >
          {copy}
        </ReadingSearch>
        {query.trim() && !count && (
          <p role="status" className="mt-1 text-xs text-muted">
            没有找到匹配的内容
          </p>
        )}
      </div>
      {children}
    </Query.Provider>
  );
}

export function ScrollHints({
  panel,
  label,
  revision,
}: {
  panel: Panel;
  label: string;
  revision: unknown;
}) {
  const [edges, setEdges] = useState(0);
  useLayoutEffect(() => {
    const box = panel.current;
    if (!box) {
      setEdges(0);
      return;
    }
    const measure = () =>
      setEdges(
        (box.scrollTop > 5 ? 1 : 0) |
          (box.scrollHeight - box.clientHeight - box.scrollTop > 5 ? 2 : 0),
      );
    measure();
    box.addEventListener("scroll", measure, { passive: true });
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(box);
    if (box.firstElementChild) observer?.observe(box.firstElementChild);
    return () => {
      observer?.disconnect();
      box.removeEventListener("scroll", measure);
    };
  }, [panel, label, revision]);
  if (!edges) return null;
  return (
    <div className="flex shrink-0 justify-center gap-3 border-t border-border bg-surface py-0.5">
      {([1, 2] as const).map((edge) => {
        if (!(edges & edge)) return null;
        const Icon = edge === 1 ? ArrowUpToLine : ArrowDownToLine;
        const title = edge === 1 ? "回到顶部" : "滚至底部";
        return (
          <Button
            key={edge}
            variant="ghost"
            size="compact"
            className="gap-1 text-secondary"
            aria-label={label + title}
            onClick={() => {
              const box = panel.current;
              if (box) scrollReading(box, edge === 1 ? 0 : box.scrollHeight);
            }}
          >
            <Icon aria-hidden />
            {title}
          </Button>
        );
      })}
    </div>
  );
}
