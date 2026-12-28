import { useInfiniteQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { Link, useSearchParams } from "react-router-dom";
import type { ApiSchemas } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { getTaskTrace, tracePageSize, type Task } from "../api/tasks";
import { CopyValue } from "../components/CopyValue";
import { RowSkeletons } from "../components/Loading";
import { Pagination } from "../components/Pagination";
import { ReadFailure } from "../components/ReadFailure";
import { TaskStatusBadge } from "../components/taskStatus";
import { useCursorPagination } from "../lib/usePagination";
import { readSessionFilter } from "./live/sessionTasks";
import { taskTitle } from "./taskPresentation";
import { useVisibleRecords } from "./useCallLookup";

type SliceItem = ApiSchemas["TaskSliceItem"];
const labels = {
  segment: "同一分片",
  window: "主分段窗口",
  neighbor: "相邻窗口使用了本片上下文",
  input: "已核实输入版本",
  citation: "结果含本片引用",
};
const roles = { output: "产出", input: "输入", citation: "引用" };

function SliceRow({ item, source }: { item: SliceItem; source: Task }) {
  const [params] = useSearchParams();
  const current = item.id === source.id;
  const session = source.context?.live_session_id;
  const fromLive =
    params.size === 2 && params.get("from") === "live" && params.get("live_session_id") === session;
  const heading = (
    <>
      <span className="min-w-0 flex-1 break-words font-medium text-ink">
        {taskTitle(item.kind, item.stage)}
        <span className="ml-1 font-mono text-xs text-muted" title={item.id}>
          #{item.id.slice(0, 8)}
        </span>
      </span>
      <TaskStatusBadge state={item.state} />
    </>
  );
  return (
    <li className="space-y-1 border-b border-border py-2 last:border-none">
      {current ? (
        <div className="flex items-center gap-1" aria-current="true">
          {heading}
          <span className="text-xs text-accent">当前</span>
        </div>
      ) : (
        <Link
          to={"/tasks/" + item.id}
          state={{
            sliceOrigin: {
              target: item.id,
              source: source.id,
              session,
              sequence: source.context?.sequence,
              fromLive,
            },
          }}
          className="flex items-center gap-1 rounded-control hover:bg-surface-muted"
        >
          {heading}
          <ChevronRight aria-hidden className="size-4 shrink-0 text-accent" />
        </Link>
      )}
      <p className="text-xs text-secondary">
        {labels[item.match]}
        {!item.versions.length && " · 未核实具体版本"}
      </p>
      {item.versions.map((v) => {
        const label =
          roles[v.role] + (v.kind === "raw_asr" ? "原稿" : "校对稿") + " V" + String(v.revision);
        return (
          <div
            className="flex flex-wrap items-center gap-1 text-xs text-secondary"
            key={v.role + v.id}
          >
            <span>{label}</span>
            <span className="font-mono text-muted" title={v.id}>
              #{v.id.slice(-8)}
            </span>
            <CopyValue compact label={label + "编号"} value={v.id} />
          </div>
        );
      })}
    </li>
  );
}

export function TaskSliceTrace({ task }: { task: Task }) {
  const session = task.context?.live_session_id;
  const seq = task.context?.sequence;
  const query = useInfiniteQuery({
    queryKey: [...queryKeys.task(task.id), "trace", "slice", session, seq],
    initialPageParam: null as string | null,
    retry: false,
    refetchOnMount: "always",
    queryFn: async ({ pageParam, signal }) => {
      const page = await getTaskTrace(task.id, "slice", pageParam, signal);
      const scope = page.slice_scope;
      const items = page.items.filter((v): v is SliceItem => "match" in v);
      if (
        !scope ||
        scope.source_task_id !== task.id ||
        scope.live_session_id !== session ||
        scope.sequence !== seq ||
        !Number.isSafeInteger(scope.part_no) ||
        scope.part_no < 1 ||
        items.length !== page.items.length ||
        !page.total_count ||
        items.some(
          (item) =>
            !readSessionFilter(item.id) ||
            !Object.hasOwn(labels, item.match) ||
            !Array.isArray(item.versions),
        ) ||
        (page.next_cursor && page.next_cursor === pageParam)
      )
        throw new Error("未核实同片任务范围");
      return { ...page, slice_scope: scope, items };
    },
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const records = useVisibleRecords(query);
  const pagination = useCursorPagination("task.trace.slice", task.id, query, tracePageSize);
  const page = records?.pages[pagination.page];
  if (query.isPending || (!query.isFetchedAfterMount && query.isFetching))
    return <RowSkeletons label="读取同片追溯" rows={2} />;
  if (!page || (query.isError && !query.isFetchNextPageError))
    return (
      <ReadFailure name="同片追溯" retry={() => void query.refetch()} retrying={query.isFetching} />
    );
  return (
    <div className="space-y-2 rounded-lg bg-surface-muted/60 p-3 text-sm">
      <p className="font-medium tabular-nums text-ink">
        第 {page.slice_scope.part_no} 段 · 分片 #{seq} · 共 {page.total_count} 个任务
      </p>
      <p className="text-xs leading-5 text-secondary">
        按处理阶段排列，含当前任务。窗口覆盖不代表采用，输入版本也不等同于结果引用。
      </p>
      <ol aria-label="同片任务">
        {page.items.map((item) => (
          <SliceRow key={item.id} item={item} source={task} />
        ))}
      </ol>
      {page.total_count === 1 && (
        <p className="text-xs text-secondary">暂未找到有依据的其他阶段任务。</p>
      )}
      <Pagination flush {...pagination.controls} />
    </div>
  );
}
