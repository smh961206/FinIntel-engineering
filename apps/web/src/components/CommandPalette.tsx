import { Command, Search, Sparkles } from "lucide-react";
import { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./ui/dialog";
import { Input } from "./ui/input";
import { navigationItems } from "./navigation";
import { openedTabPath } from "../stores/layoutStore";

export function CommandPalette({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [query, setQuery] = useState("");
  const navigate = useNavigate();
  const filtered = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase("zh-CN");
    if (normalized.length === 0) {
      return navigationItems;
    }
    return navigationItems.filter(
      (item) =>
        item.title.toLocaleLowerCase("zh-CN").includes(normalized) ||
        item.description.toLocaleLowerCase("zh-CN").includes(normalized),
    );
  }, [query]);

  function select(path: string) {
    void navigate(openedTabPath(path));
    onOpenChange(false);
    setQuery("");
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) {
          setQuery("");
        }
      }}
    >
      <DialogContent>
        <DialogTitle className="flex items-center gap-2">
          <Command aria-hidden="true" className="size-5 text-accent" />
          全局搜索
        </DialogTitle>
        <DialogDescription>
          搜索导航入口。内容与知识库搜索 API 尚未接入，当前不会返回或模拟业务结果。
        </DialogDescription>
        <div className="relative mt-4">
          <Search
            aria-hidden="true"
            className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted"
          />
          <Input
            autoFocus
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="跳转到页面…"
            className="pl-9"
          />
        </div>
        <div className="app-scrollbar mt-3 max-h-[52vh] overflow-y-auto">
          {filtered.length > 0 ? (
            <ul aria-label="搜索结果" className="space-y-1">
              {filtered.map((item, index) => {
                const Icon = item.icon;
                return (
                  <li
                    key={`${query}-${item.path}`}
                    className="fi-command-item"
                    style={{ animationDelay: `${Math.min(index, 8) * 18}ms` }}
                  >
                    <button
                      type="button"
                      onClick={() => select(item.path)}
                      className="flex w-full items-center gap-3 rounded-[6px] px-3 py-2 text-left hover:bg-surface-muted"
                    >
                      <Icon aria-hidden="true" className="size-4 text-secondary" />
                      <span className="min-w-0 flex-1">
                        <span className="block text-sm font-medium text-ink">{item.title}</span>
                        <span className="block truncate text-xs text-muted">
                          {item.description}
                        </span>
                      </span>
                      <span className="text-xs text-muted">{item.group}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : (
            <div className="flex flex-col items-center gap-2 px-4 py-10 text-center text-sm text-secondary">
              <Sparkles aria-hidden="true" className="size-5 text-muted" />
              没有匹配的导航入口。业务全文搜索尚未接入。
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
