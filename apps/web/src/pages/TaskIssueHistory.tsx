import { Button } from "../components/ui/button";
import { Link, useSearchParams } from "react-router-dom";
import type { Task } from "../api/tasks";
import { formatBeijingTime } from "../lib/utils";
import {
  historyAvailable,
  knownTaskReason,
  successorFor,
  taskReasonLabel,
  taskStatusInfo,
} from "./taskPresentation";
import { safeErrorCode } from "./taskGuidance";

export function TaskSuccessor({
  successor,
}: {
  successor: NonNullable<ReturnType<typeof successorFor>>;
}) {
  const [params] = useSearchParams();
  const fromLive =
    !!successor.session &&
    params.size === 2 &&
    params.get("from") === "live" &&
    params.get("live_session_id") === successor.session;
  return (
    <Button asChild variant="secondary" size="compact">
      <Link to={"/tasks/" + successor.id} state={{ recoveryOrigin: { ...successor, fromLive } }}>
        查看后继任务 #{successor.id.slice(0, 8)}
      </Link>
    </Button>
  );
}

const states = { FAILED: "失败", LOST: "执行失联" };

export function TaskIssueHistory({ task, error }: { task: Task; error: string | null }) {
  if (!historyAvailable(task)) return null;
  const { historical, display, title, retryDelivered, impact } = taskStatusInfo(task, error);
  const history = task.context?.issue_history;
  const successor = successorFor(task, error);
  const original = historical ? taskReasonLabel(task.reason) : null;
  const groups = history?.groups;
  return (
    <section
      aria-label="异常与恢复历史"
      className="mb-3 space-y-2 rounded-lg bg-surface-muted/60 p-3 text-xs leading-5 text-secondary"
    >
      <h4 className="text-sm font-medium text-ink">异常与恢复历史</h4>
      <p>{retryDelivered ? impact : title}</p>
      {original && <p className="wrap-anywhere">原任务记录 · {original}</p>}
      {historical && task.missing_inputs.length > 0 && (
        <p className="wrap-anywhere">原任务缺失输入 · {task.missing_inputs.join("、")}</p>
      )}
      {successor ? (
        <TaskSuccessor successor={successor} />
      ) : (
        display === "RECOVERED" && <p>未提供可查看的后继任务，保留已核验的恢复结论。</p>
      )}
      {groups?.length ? (
        <ol className="divide-y divide-border border-t border-border">
          {groups.map((group) => {
            const code = safeErrorCode(group.code);
            const label = group.label ?? knownTaskReason(code);
            const first = group.first_at
              ? formatBeijingTime(group.first_at, "exact")
              : "时间未留存";
            const last = group.last_at ? formatBeijingTime(group.last_at, "exact") : "时间未留存";
            return (
              <li key={group.first_attempt} className="space-y-1 py-2 last:pb-0">
                <div className="flex flex-wrap items-baseline justify-between gap-1">
                  <span className="font-medium text-ink">
                    {states[group.state]}
                    {label && " · " + label}
                  </span>
                  <span className="tabular-nums">{group.count} 次</span>
                </div>
                <p className="font-mono wrap-anywhere">{code ?? "错误码未留存"}</p>
                <p className="tabular-nums">
                  首次 · 第 {group.first_attempt} 次尝试 · {first}
                </p>
                {group.count > 1 && (
                  <p className="tabular-nums">
                    末次 · 第 {group.last_attempt} 次尝试 · {last}
                  </p>
                )}
              </li>
            );
          })}
        </ol>
      ) : (
        <p>没有可归并的异常尝试记录，请核对执行步骤。</p>
      )}
    </section>
  );
}
