import type { ApiSchemas } from "../../api/client";
import { liveDelay } from "./sessionPresentation";

type Panel = "逐字稿" | "时间轴";
type Group = ApiSchemas["LiveTaskGroup"];
const stages: Record<Group["kind"], [Panel, string]> = {
  "live_segment.asr": ["逐字稿", "转写"],
  "live_segment.correct": ["逐字稿", "校对"],
  "transcript.reading_layout": ["逐字稿", "排版"],
  "timeline.delta": ["时间轴", "时间轴更新"],
  "live.topics": ["时间轴", "主题提取"],
};
const labels = {
  FAILED: "失败记录",
  PARTIAL_SUCCESS: "部分完成记录",
  RUNNING: "处理中",
  PENDING: "等待处理",
};

export function ReadingStatus({
  session,
  panel,
}: {
  session: ApiSchemas["LiveSession"];
  panel: Panel;
}) {
  const groups = session.task_groups?.filter((group) => stages[group.kind][0] === panel) ?? [];
  const delay = liveDelay(session);
  if (!groups.length && !delay) return null;
  return (
    <div role="status" className="flex flex-wrap gap-x-3 gap-y-1 px-4 py-1 text-xs text-secondary">
      {groups.map(({ kind, state, count, task_id }) => {
        const warning = state === "FAILED" || state === "PARTIAL_SUCCESS";
        const text = stages[kind][1] + labels[state] + (count > 1 ? `（${count} 项）` : "");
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
  );
}
