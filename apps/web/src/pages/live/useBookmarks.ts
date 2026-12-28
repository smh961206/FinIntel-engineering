import { useEffect, useState } from "react";

// 始终记录场次绝对时间。直播窗口滚动或补回前段录像时，显示原点可能变化。
function readMarks(key: string): number[] | null {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(key) ?? "[]");
    if (!Array.isArray(parsed) || !parsed.every((ms) => Number.isSafeInteger(ms) && ms >= 0))
      return null;
    return parsed.sort((a: number, b: number) => a - b) as number[];
  } catch {
    return null;
  }
}

export function useBookmarks(session: string) {
  const key = "finintel.live.bookmarks." + session;
  const [stored, setStored] = useState(() => ({ key, marks: readMarks(key) }));
  const [failure, setFailure] = useState(false);
  const marks = stored.key === key ? stored.marks : readMarks(key);
  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (!event.key || event.key === key) setStored({ key, marks: readMarks(key) });
    };
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, [key]);
  function update(ms: number, remove: boolean) {
    const current = readMarks(key);
    if (!current) {
      setStored({ key, marks: null });
      return;
    }
    const next = current.filter((item) => Math.floor(item / 1000) !== Math.floor(ms / 1000));
    if (!remove) next.push(ms);
    next.sort((a, b) => a - b);
    try {
      if (next.length) localStorage.setItem(key, JSON.stringify(next));
      else localStorage.removeItem(key);
      setStored({ key, marks: next });
      setFailure(false);
    } catch {
      setFailure(true);
    }
  }
  return {
    marks: marks ?? [],
    error:
      marks === null
        ? "无法读取本机收藏"
        : failure
          ? "保存失败，请检查浏览器存储权限或可用空间"
          : "",
    update,
  };
}
