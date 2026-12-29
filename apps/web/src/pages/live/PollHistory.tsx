import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, Radio } from "lucide-react";
import { api } from "../../api/client";
import { Button } from "../../components/ui/button";
import { formatBeijingTime } from "../../lib/utils";

const states = { LIVE: "直播中", OFFLINE: "未开播", UNKNOWN: "状态未知" };
const reasons = {
  AUTH: "授权待检查",
  BINDING: "房间待核对",
  ERROR: "读取失败",
  LIMITED: "平台限频",
  PAUSED: "已暂停",
  VERIFY: "等待验证",
};

export function PollRecords({ sessionId, ongoing }: { sessionId: string; ongoing: boolean }) {
  const [before, setBefore] = useState<string>();
  const query = useQuery({
    queryKey: ["live", sessionId, "polls", before ?? null],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/live-sessions/{session_id}/polls", {
        params: { path: { session_id: sessionId }, query: before ? { before } : {} },
        signal,
      });
      if (!data || data.session_id !== sessionId) throw new Error("轮询记录与场次不符");
      return data;
    },
    retry: false,
    refetchInterval: ongoing && !before ? 15000 : false,
  });
  const page = query.data;
  const next = page?.next_cursor;
  return (
    <div className="mt-2 space-y-2 border-t border-border pt-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-secondary">北京时间 · 最近在前 · 仅列本场已保存的检测结果</p>
        <div className="flex gap-2">
          <Button
            disabled={!before && query.isFetching}
            onClick={() => (before ? setBefore(undefined) : void query.refetch())}
          >
            {before ? "返回最新" : "刷新记录"}
          </Button>
          {next && <Button onClick={() => setBefore(next)}>更早记录</Button>}
        </div>
      </div>
      {query.isPending && <p role="status">正在读取轮询记录…</p>}
      {query.isError && (
        <p role="alert" className="text-warning">
          轮询记录读取失败。{page ? "以下为上次记录。" : "请重新读取最新记录。"}
        </p>
      )}
      {page?.items.length === 0 && (
        <p className="text-sm text-secondary">
          本场暂无逐次轮询记录。历史场次不会根据轮询间隔补造记录。
        </p>
      )}
      {!!page?.items.length && (
        <ol
          tabIndex={0}
          aria-label="逐次轮询明细"
          className="max-h-64 divide-y divide-border overflow-y-auto text-xs tabular-nums"
        >
          {page.items.map((row) => (
            <li
              key={row.id}
              className="grid gap-1 py-2 sm:grid-cols-[1.1fr_1fr_0.7fr_1.5fr] sm:gap-3"
            >
              <time dateTime={row.checked_at}>{formatBeijingTime(row.checked_at)}</time>
              <span className={row.status === "UNKNOWN" ? "text-warning" : "font-medium"}>
                {states[row.status]}
                {row.reason ? " · " + reasons[row.reason] : ""}
              </span>
              <span className="text-secondary">
                {row.duration_ms == null ? "耗时未记录" : "耗时 " + String(row.duration_ms) + " ms"}
              </span>
              <span className="text-secondary">
                {row.next_at ? "当时计划 " + formatBeijingTime(row.next_at) : "未安排下次轮询"}
              </span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export function PollHistory({ sessionId, ongoing }: { sessionId: string; ongoing: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const id = useId();
  return (
    <section className="surface-panel px-3 sm:px-4">
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={id}
        className="flex min-h-11 w-full items-center gap-2 text-sm font-medium"
        onClick={() => setExpanded((x) => !x)}
      >
        <Radio aria-hidden className="size-4 text-accent" />
        逐次轮询记录
        <ChevronDown aria-hidden className={"ml-auto size-4 " + (expanded ? "rotate-180" : "")} />
      </button>
      <div id={id} hidden={!expanded} className="pb-3">
        {expanded && <PollRecords key={sessionId} sessionId={sessionId} ongoing={ongoing} />}
      </div>
    </section>
  );
}
