import { ArrowLeft } from "lucide-react";
import { Link } from "react-router-dom";
import { Button } from "../../components/ui/button";
import { liveTaskHref } from "../taskPresentation";
import type { TaskResultOrigin } from "./useTaskResultOrigin";

export function TaskResultNotice({
  origin,
  message,
}: {
  origin: TaskResultOrigin;
  message?: string | undefined;
}) {
  const { task, retry } = origin;
  const sessionId = task?.context?.live_session_id;
  return (
    <aside
      aria-label="来源任务"
      className="surface-panel flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2 text-sm"
    >
      <span role="status" className="min-w-0 flex-1 basis-52 text-secondary">
        {origin.pending ? "正在核对来源任务…" : (origin.issue ?? message)}
      </span>
      {retry && (
        <Button size="compact" onClick={retry}>
          重新核对
        </Button>
      )}
      {task && sessionId && (
        <Button asChild size="compact" variant="secondary">
          <Link to={liveTaskHref(task.id, sessionId)}>
            <ArrowLeft aria-hidden />
            返回任务详情
          </Link>
        </Button>
      )}
    </aside>
  );
}
