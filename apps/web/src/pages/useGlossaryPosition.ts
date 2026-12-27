import { useCallback, useRef } from "react";
import { tabIdentity, useLayoutStore } from "../stores/layoutStore";
import { readTabValue, useTabIdentity } from "../stores/tabState";

type Selection = {
  revision: string;
  length: number;
  start: number;
  end: number;
  direction: "forward" | "backward" | "none";
};

// 搜索内容由原来的标签筛选保存，位置只随词库范围和版本恢复，不主动聚焦。
export function useGlossarySelection(scope: string, revision: string) {
  const tab = useTabIdentity();
  return useCallback(
    (container: HTMLDivElement | null) => {
      const input = container?.querySelector<HTMLInputElement>("input[data-search-field]");
      if (!tab || !input) return;
      const key = "glossary-selection:" + scope;
      const saved = readTabValue<Selection | null>(tab, key, null);
      if (
        saved?.revision === revision &&
        saved.length === input.value.length &&
        Number.isInteger(saved.start) &&
        Number.isInteger(saved.end) &&
        saved.start >= 0 &&
        saved.start <= saved.end &&
        saved.end <= input.value.length &&
        ["forward", "backward", "none"].includes(saved.direction)
      ) {
        input.setSelectionRange(saved.start, saved.end, saved.direction);
      }
      const remember = () => {
        const state = useLayoutStore.getState();
        if (!state.tabs.some((t) => tabIdentity(t.path) === tab)) return;
        if (!input.value && !state.viewStates[tab]?.values[key]) return;
        const selection: Selection = {
          revision,
          length: input.value.length,
          start: input.selectionStart ?? 0,
          end: input.selectionEnd ?? 0,
          direction: input.selectionDirection ?? "none",
        };
        state.setTabValue(tab, key, JSON.stringify(selection));
      };
      window.addEventListener("pagehide", remember);
      return () => {
        remember();
        window.removeEventListener("pagehide", remember);
      };
    },
    [tab, scope, revision],
  );
}

// 重命名、删除或过滤会卸载原按钮。此时选择同一行或上一行的编辑操作，避免误触连续删除。
export function useTermFocus() {
  const table = useRef<HTMLTableElement>(null);
  const add = useRef<HTMLButtonElement>(null);
  const source = useRef<{ button: HTMLButtonElement; index: number } | null>(null);
  function remember(button: HTMLButtonElement, index = -1) {
    source.current = { button, index };
  }
  function restore(event: Event) {
    event.preventDefault();
    const action = source.current;
    if (!action || document.activeElement !== document.body) return;
    source.current = null;
    const rows = table.current?.querySelectorAll<HTMLButtonElement>("[data-edit-term]");
    const near = rows?.[Math.min(action.index, rows.length - 1)];
    const target = action.button.isConnected ? action.button : (near ?? add.current);
    if (target?.isConnected && !target.closest('[aria-hidden="true"], [inert]')) {
      target.focus({ preventScroll: true });
    }
  }
  return { table, add, remember, restore };
}
