import { ChevronDown, ChevronUp, Settings2, Star } from "lucide-react";
import { useRef } from "react";

import { useLayoutStore } from "../stores/layoutStore";
import { cn } from "../lib/utils";
import { visibleNavigation, type NavigationItem } from "./navigation";
import { Button } from "./ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "./ui/dialog";

export function NavigationFavorites({
  collapsed,
  favorites,
  selectedPath,
  onSelect,
}: {
  collapsed: boolean;
  favorites: NavigationItem[];
  selectedPath: string | null;
  onSelect: (path: string | null) => void;
}) {
  const save = useLayoutStore((state) => state.setFavoritePaths);
  const selected = useRef<HTMLButtonElement>(null);
  const paths = favorites.map(({ path }) => path);
  const others = visibleNavigation(false).filter((item) => !paths.includes(item.path));

  function move(index: number, offset: number) {
    const target = index + offset;
    if (target < 0 || target >= paths.length) return;
    const next = paths.slice();
    next.splice(target, 0, ...next.splice(index, 1));
    save(next);
  }

  return (
    <Dialog open={selectedPath !== null} onOpenChange={(open) => onSelect(open ? "" : null)}>
      <DialogTrigger asChild>
        <Button
          variant="ghost"
          size="compact"
          aria-label="管理常用入口"
          title="管理常用入口"
          className={cn("mb-1 w-full px-2 text-muted", !collapsed && "justify-start")}
        >
          <Star aria-hidden />
          {!collapsed && (
            <>
              {paths.length ? "常用" : "添加常用"}
              <Settings2 aria-hidden className="ml-auto" />
            </>
          )}
        </Button>
      </DialogTrigger>
      <DialogContent
        variant="form"
        className="fi-navigation"
        onOpenAutoFocus={(event) => {
          if (selected.current) {
            event.preventDefault();
            selected.current.focus();
          }
        }}
      >
        <DialogHeader>
          <DialogTitle icon={Star}>管理常用入口</DialogTitle>
          <DialogDescription>
            固定到侧栏顶部，取消固定后回到原分组。调整自动保存，已打开的标签不变。
          </DialogDescription>
        </DialogHeader>
        <DialogBody>
          <ul className="divide-y divide-border">
            {[...favorites, ...others].map(({ path, title }, index) => {
              const pinned = index < paths.length;
              return (
                <li key={path} className="flex items-center gap-1 py-1">
                  <span
                    className={cn("mr-auto min-w-0 text-sm", pinned && "font-medium text-accent")}
                  >
                    {title}
                  </span>
                  {pinned && (
                    <>
                      <Button
                        variant="ghost"
                        size="icon"
                        aria-label={"上移" + title}
                        aria-disabled={index === 0}
                        className="aria-disabled:opacity-40"
                        onClick={() => move(index, -1)}
                      >
                        <ChevronUp aria-hidden />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        aria-label={"下移" + title}
                        aria-disabled={index === paths.length - 1}
                        className="aria-disabled:opacity-40"
                        onClick={() => move(index, 1)}
                      >
                        <ChevronDown aria-hidden />
                      </Button>
                    </>
                  )}
                  <Button
                    ref={path === selectedPath ? selected : undefined}
                    size="compact"
                    variant={pinned ? "ghost" : "secondary"}
                    aria-label={(pinned ? "取消固定" : "固定") + title}
                    onClick={() =>
                      save(pinned ? paths.filter((value) => value !== path) : [...paths, path])
                    }
                  >
                    {pinned ? "取消固定" : "固定"}
                  </Button>
                </li>
              );
            })}
          </ul>
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}
