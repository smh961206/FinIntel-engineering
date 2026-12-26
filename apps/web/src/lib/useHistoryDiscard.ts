import { useEffect, useState } from "react";

export function discardEffect(current: boolean, fallback = "当前发布版") {
  return current ? `丢弃后将切回${fallback}。` : "丢弃后仍保留当前查看的版本。";
}

export type HistoryDiscard = { revision: number; index: number };

// 只在服务端确认成功后调用。列表由业务接口刷新，保留原位置用于恢复键盘焦点。
export function useHistoryDiscard(open: boolean, rows: readonly { revision: number }[]) {
  const [discarded, setDiscarded] = useState<HistoryDiscard | null>(null);
  function markDiscarded(revision: number) {
    if (open) setDiscarded({ revision, index: rows.findIndex((row) => row.revision === revision) });
  }
  useEffect(() => {
    if (!open && discarded) setDiscarded(null);
  }, [discarded, open]);
  return { discarded, markDiscarded };
}
