import { useState } from "react";
import type { Notice } from "../api/notifications";

export function useNotificationSelection(scope: string, visible: Notice[]) {
  const [selection, setSelection] = useState({ scope, versions: new Map<string, number>() });
  const unread = visible.filter((item) => !item.read_at);
  const selected = unread.filter(
    (item) => selection.scope === scope && selection.versions.get(item.id) === item.revision,
  );
  const choose = (items: Notice[]) =>
    setSelection({ scope, versions: new Map(items.map(({ id, revision }) => [id, revision])) });

  // 切页、失权或通知换版时立即丢弃失效选择，返回旧页也不能把它们重新勾上。
  if (selection.scope !== scope || selected.length !== selection.versions.size) choose(selected);

  return {
    selected,
    available: unread.length,
    clear: () => choose([]),
    selectPage: () => choose(unread),
    toggle: (item: Notice) =>
      choose(
        selected.includes(item) ? selected.filter((row) => row !== item) : [...selected, item],
      ),
  };
}
