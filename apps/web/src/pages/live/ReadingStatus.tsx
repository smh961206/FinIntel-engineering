import type { ApiSchemas } from "../../api/client";
import { liveDelay } from "./sessionPresentation";

type Group = ApiSchemas["LiveTaskGroup"];
const stages: Record<Group["kind"], string> = {
  "live_segment.asr": "转写",
  "live_segment.correct": "校对",
  "transcript.reading_layout": "排版",
  "timeline.delta": "时间轴更新",
  "live.topics": "主题提取",
};
const labels = {
  FAILED: "失败记录",
  PARTIAL_SUCCESS: "部分完成记录",
  RUNNING: "处理中",
  PENDING: "等待处理",
};

export function ReadingStatus({ session }: { session: ApiSchemas["LiveSession"] }) {
  const groups = session.task_groups ?? [];
  const delay = liveDelay(session);
  if (!groups.length && !delay) return null;
  return (
    <section aria-label="本场任务提示" className="space-y-2">
      <h3 className="text-sm font-semibold">本场任务提示</h3>
      <div role="status" className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-secondary">
        {groups.map(({ kind, state, count, task_id }) => {
          const warning = state === "FAILED" || state === "PARTIAL_SUCCESS";
          const text = stages[kind] + labels[state] + (count > 1 ? `（${count} 项）` : "");
          return (
            <a
              key={kind + state}
              href={"/tasks/" + task_id}
              title={
                warning
                  ? "本场累计任务记录，包含后续已恢复的任务。点击查看任务详情"
                  : count > 1
                    ? "查看其中一项任务的详情"
                    : "查看任务详情"
              }
              className={warning ? "text-warning underline underline-offset-2" : "hover:underline"}
            >
              {text}
            </a>
          );
        })}
        {delay && <span className="text-warning">本场 {delay}</span>}
      </div>
    </section>
  );
}
