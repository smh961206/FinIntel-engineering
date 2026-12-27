import {
  Fragment,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { createPortal } from "react-dom";

import { useTabAudio } from "../pages/live/workspacePlayback";
import { cn } from "../lib/utils";
import { tabsToClose, type AppTab } from "../stores/layoutStore";

interface TabContextMenuProps {
  tab: AppTab;
  comparison?: Pick<MenuAction, "label" | "onSelect"> | undefined;
  tabs: AppTab[];
  x: number;
  y: number;
  onTogglePin: () => void;
  onCloseCurrent: () => void;
  onCloseOthers: () => void;
  onCloseRight: () => void;
  onCloseAll: () => void;
  onReopen: (() => void) | undefined;
  onDismiss: (restoreFocus?: boolean) => void;
}

interface MenuAction {
  label: string;
  disabled: boolean;
  onSelect: () => void;
  separated?: boolean;
}

export function TabContextMenu({
  tab,
  tabs,
  x,
  y,
  comparison,
  onTogglePin,
  onCloseCurrent,
  onCloseOthers,
  onCloseRight,
  onCloseAll,
  onReopen,
  onDismiss,
}: TabContextMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null);
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const [position, setPosition] = useState({ left: x, top: y });

  const audio = useTabAudio(tab.path);
  const keepPinned = tabs.some((item) => item.pinned);
  const actions: MenuAction[] = [
    {
      label: "关闭当前",
      disabled: tab.path === "/",
      onSelect: onCloseCurrent,
    },
    {
      label: "关闭其它",
      disabled: !tabsToClose(tabs, "others", tab.path).length,
      onSelect: onCloseOthers,
    },
    {
      label: "关闭右侧",
      disabled: !tabsToClose(tabs, "right", tab.path).length,
      onSelect: onCloseRight,
    },
    {
      label: tab.pinned ? "取消固定标签" : "固定标签",
      disabled: tab.path === "/",
      onSelect: onTogglePin,
      separated: true,
    },
    ...(comparison ? [{ ...comparison, disabled: false }] : []),
    ...(audio
      ? [
          {
            label: audio.muted ? "取消标签静音" : "标签静音",
            disabled: false,
            onSelect: () => {
              audio.toggle();
              onDismiss(true);
            },
          },
        ]
      : []),
    {
      label: keepPinned ? "关闭全部未固定标签" : "关闭全部",
      disabled: !tabsToClose(tabs, "all").length,
      onSelect: onCloseAll,
    },
    {
      label: "重新打开关闭的标签",
      disabled: !onReopen,
      onSelect: () => onReopen?.(),
      separated: true,
    },
  ];

  useLayoutEffect(() => {
    const rect = menuRef.current?.getBoundingClientRect();
    if (rect !== undefined) {
      const margin = 8;
      setPosition({
        left: Math.max(margin, Math.min(x, window.innerWidth - rect.width - margin)),
        top: Math.max(margin, Math.min(y, window.innerHeight - rect.height - margin)),
      });
    }
    itemRefs.current.find((item) => item !== null && !item.disabled)?.focus();
  }, [tab.path, x, y]);

  useEffect(() => {
    const handlePointerDown = (event: PointerEvent) => {
      if (
        menuRef.current !== null &&
        event.target instanceof Node &&
        menuRef.current.contains(event.target)
      ) {
        return;
      }
      onDismiss(false);
    };
    const handleDismiss = () => {
      onDismiss(false);
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onDismiss(true);
      }
    };
    document.addEventListener("pointerdown", handlePointerDown, true);
    document.addEventListener("keydown", handleKeyDown);
    window.addEventListener("resize", handleDismiss);
    window.addEventListener("blur", handleDismiss);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown, true);
      document.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("resize", handleDismiss);
      window.removeEventListener("blur", handleDismiss);
    };
  }, [onDismiss]);

  function moveFocus(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key === "Tab") {
      onDismiss(false);
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      return;
    }
    const enabledItems = itemRefs.current.filter(
      (item): item is HTMLButtonElement => item !== null && !item.disabled,
    );
    if (enabledItems.length === 0) {
      return;
    }
    event.preventDefault();
    const currentIndex = enabledItems.findIndex((item) => item === document.activeElement);
    const nextIndex =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? enabledItems.length - 1
          : event.key === "ArrowDown"
            ? (currentIndex + 1) % enabledItems.length
            : (currentIndex - 1 + enabledItems.length) % enabledItems.length;
    enabledItems[nextIndex]?.focus();
  }

  return createPortal(
    <div
      ref={menuRef}
      role="menu"
      aria-label="标签页操作"
      className="fi-popover fixed z-50 max-h-[calc(100dvh-16px)] w-44 overflow-y-auto rounded-[8px] border border-border bg-surface p-1 text-ink shadow-[var(--fi-shadow)]"
      style={{ left: position.left, top: position.top }}
      onContextMenu={(event) => event.preventDefault()}
      onKeyDown={moveFocus}
    >
      {actions.map((action, index) => (
        <Fragment key={action.label}>
          {action.separated === true ? (
            <div role="separator" className="my-1 h-px bg-border" />
          ) : null}
          <button
            ref={(node) => {
              itemRefs.current[index] = node;
            }}
            type="button"
            role="menuitem"
            disabled={action.disabled}
            className={cn(
              "flex h-8 pointer-coarse:h-11 w-full items-center rounded-[5px] px-2.5 text-left text-xs transition-[background-color,color,transform] duration-150 ease-out active:scale-[0.99]",
              action.disabled
                ? "cursor-not-allowed text-muted opacity-45"
                : "text-ink hover:bg-surface-muted focus:bg-surface-muted",
            )}
            onClick={action.onSelect}
          >
            {action.label}
          </button>
        </Fragment>
      ))}
    </div>,
    document.body,
  );
}
