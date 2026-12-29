import { comparisonLabel } from "./useComparison";
import { Check, Columns2, ChevronDown, Pin, PinOff, X } from "lucide-react";
import { type RefObject, useLayoutEffect, useRef, useState } from "react";
import { isComposingKey } from "../lib/isComposingKey";
import { useNavigate } from "react-router-dom";
import { tabIdentity, type AppTab } from "../stores/layoutStore";
import { navigationItemForPath } from "./navigation";
import { Button } from "./ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "./ui/popover";
import { SearchInput } from "./ui/search-input";

type Item = AppTab & { active: boolean; dirty: boolean };
export function TabSwitcher({
  tabList,
  items,
  compare,
  onTogglePin,
  onClose,
}: {
  tabList: RefObject<HTMLDivElement | null>;
  items: readonly Item[];
  compare?: ((path: string) => void) | undefined;
  onTogglePin: (path: string) => void;
  onClose: (path: string) => void;
}) {
  const navigate = useNavigate();
  const panel = useRef<HTMLDivElement>(null);
  const [hidden, setHidden] = useState(0);
  useLayoutEffect(() => {
    const list = tabList.current;
    if (!list || typeof ResizeObserver === "undefined") return;
    const measure = () => {
      const home = list.firstElementChild?.getBoundingClientRect();
      const right = list.getBoundingClientRect().right;
      if (!home?.width || list.scrollWidth <= list.clientWidth) {
        setHidden(0);
        return;
      }
      // 总览固定在左边，统计两端未完整露出的标签。
      let count = 0;
      for (const tab of list.children) {
        if (tab === list.firstElementChild) continue;
        const rect = tab.getBoundingClientRect();
        if (rect.left < home.right - 1 || rect.right > right + 1) count++;
      }
      setHidden(count);
    };
    const observer = new ResizeObserver(measure);
    observer.observe(list);
    for (const tab of list.children) observer.observe(tab);
    list.addEventListener("scroll", measure);
    measure();
    return () => {
      observer.disconnect();
      list.removeEventListener("scroll", measure);
    };
  }, [tabList, items]);
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState("");
  const query = filter.trim().toLowerCase();
  const visible = items.filter((item) => item.title.toLowerCase().includes(query));
  function changeOpen(next: boolean) {
    setOpen(next);
    if (!next) setFilter("");
  }
  function select(path: string) {
    changeOpen(false);
    void navigate(path);
  }
  return (
    <Popover open={open} onOpenChange={changeOpen}>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="compact"
          className="h-11 self-center px-2 md:h-8 md:w-16 md:gap-1 pointer-coarse:min-w-11 pointer-coarse:h-11"
          aria-label={`切换已打开的标签，共${items.length}个${hidden ? `，${hidden}个未完整显示` : ""}`}
          title="查看已打开的标签"
        >
          <span className="md:hidden">已打开 {items.length}</span>
          {hidden > 0 && (
            <span className="hidden rounded-full bg-accent-soft px-1.5 py-0.5 text-xs font-semibold tabular-nums text-accent ring-1 ring-accent/25 md:inline">
              +{hidden}
            </span>
          )}
          <ChevronDown aria-hidden />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        ref={panel}
        align="end"
        className="w-96 p-0"
        aria-label="已打开的标签"
        onEscapeKeyDown={(event) => {
          if (isComposingKey(event)) {
            event.preventDefault();
          } else if (filter) {
            event.preventDefault();
            setFilter("");
            panel.current?.querySelector<HTMLInputElement>("[data-search-field]")?.focus();
          }
        }}
        onKeyDown={(event) => {
          if (isComposingKey(event.nativeEvent) || event.altKey || event.metaKey || event.ctrlKey)
            return;
          const input = event.currentTarget.querySelector<HTMLInputElement>("[data-search-field]");
          const buttons = Array.from(
            event.currentTarget.querySelectorAll<HTMLButtonElement>("[data-switch-tab]"),
          );
          const index = buttons.findIndex((button) => event.target === button);
          if (!input || (index < 0 && event.target !== input)) return;
          if (event.key === "Enter" && event.target === input && visible[0]) {
            event.preventDefault();
            select(visible[0].path);
          }
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            const next =
              event.key === "ArrowDown" ? index + 1 : index === -1 ? buttons.length - 1 : index - 1;
            (buttons[next] ?? input).focus();
          }
        }}
      >
        <div className="sticky top-0 z-10 space-y-2 border-b border-border bg-surface p-3">
          <div className="flex items-center justify-between text-sm font-semibold">
            已打开的标签
            <span className="text-xs font-normal text-muted">
              {visible.length} / {items.length}
            </span>
          </div>
          <SearchInput
            label="查找已打开的标签"
            placeholder="输入标题或短编号"
            value={filter}
            onChange={setFilter}
          />
        </div>
        <ul className="p-1">
          {visible.map((item) => {
            const Icon = navigationItemForPath(tabIdentity(item.path)).icon;
            const label =
              compare && comparisonLabel(item.path, item.active ? tabIdentity(item.path) : "");
            const PinIcon = item.pinned ? PinOff : Pin;
            return (
              <li key={tabIdentity(item.path)} className="flex items-center gap-0.5">
                <button
                  type="button"
                  data-switch-tab=""
                  aria-current={item.active ? "page" : undefined}
                  aria-description={item.pinned ? "已固定" : undefined}
                  className="flex min-h-11 min-w-0 flex-1 scroll-mt-28 items-center gap-2 rounded-control px-2 py-2 text-left text-sm hover:bg-surface-muted aria-[current=page]:bg-accent-soft aria-[current=page]:text-accent"
                  onClick={() => select(item.path)}
                >
                  <Icon aria-hidden className="size-4 shrink-0" />
                  <span className="min-w-0 flex-1 wrap-anywhere">{item.title}</span>
                  {item.dirty && <span className="shrink-0 text-xs text-warning">未保存</span>}
                  {item.active && <Check aria-hidden className="size-4 shrink-0" />}
                </button>
                {label && (
                  <Button
                    variant="ghost"
                    size="icon"
                    className="size-11"
                    title={label}
                    aria-label={label + " " + item.title}
                    onClick={() => {
                      changeOpen(false);
                      compare(item.path);
                    }}
                  >
                    <Columns2 aria-hidden />
                  </Button>
                )}
                {item.path !== "/" && (
                  <>
                    <Button
                      size="icon"
                      variant="ghost"
                      className="size-11 aria-pressed:text-accent"
                      aria-pressed={!!item.pinned}
                      title={item.pinned ? "取消固定标签" : "固定标签"}
                      aria-label={(item.pinned ? "取消固定标签 " : "固定标签 ") + item.title}
                      onClick={(event) => {
                        const button = event.currentTarget;
                        onTogglePin(item.path);
                        requestAnimationFrame(() => button.scrollIntoView({ block: "nearest" }));
                      }}
                    >
                      <PinIcon aria-hidden />
                    </Button>
                    <Button
                      size="icon"
                      variant="ghost"
                      className="size-11"
                      title="关闭标签"
                      aria-label={"关闭 " + item.title}
                      onClick={() => {
                        changeOpen(false);
                        onClose(item.path);
                      }}
                    >
                      <X aria-hidden />
                    </Button>
                  </>
                )}
              </li>
            );
          })}
        </ul>
        {!visible.length && (
          <p role="status" className="px-3 pb-4 text-center text-sm text-secondary">
            没有匹配的标签，试试其他关键词。
          </p>
        )}
      </PopoverContent>
    </Popover>
  );
}
