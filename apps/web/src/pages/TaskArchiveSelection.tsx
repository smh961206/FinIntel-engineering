import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Archive } from "lucide-react";
import { useState } from "react";
import { queryKeys } from "../api/queryKeys";
import { reviewTaskException, type Task } from "../api/tasks";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogFooter,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../components/ui/dialog";
import { useSession } from "../session/SessionProvider";
import { closureNotice } from "./TaskExceptionReview";
import { needsReconciliation, taskDisplayState } from "./taskGuidance";
import { taskKindTitle } from "./taskPresentation";

export function TaskArchiveSelection({
  tasks,
  manual = false,
}: {
  tasks: Task[];
  manual?: boolean;
}) {
  const action = manual ? "人工结案" : "归档";
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(0);
  const options = tasks.flatMap((task) => {
    const tag = manual ? task.context?.closure_tag : task.context?.review_tag;
    if (!tag || task.state !== "FAILED" || task.context?.archived) return [];
    if (manual ? taskDisplayState(task) !== "DELIVERY_PENDING" : needsReconciliation(task))
      return [];
    return [{ id: task.id, tag, title: taskKindTitle(task), source: task.context?.content_title }];
  });
  const chosen = options.filter((item) => picked.includes(item.tag));
  const update = useMutation({
    retry: false,
    mutationFn: async (batch: typeof options) => {
      for (const [index, item] of batch.entries()) {
        await reviewTaskException(item.id, true, item.tag, csrfToken, manual);
        setConfirmed(index + 1);
      }
    },
    onSettled: async (_data, _error, batch) => {
      await Promise.all([
        client.invalidateQueries({ queryKey: queryKeys.tasks }),
        ...batch.map((item) => client.invalidateQueries({ queryKey: queryKeys.task(item.id) })),
      ]);
    },
  });
  if (!options.length && !open) return null;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (update.isPending) return;
        setOpen(next);
        setPicked([]);
        setConfirmed(0);
        update.reset();
      }}
    >
      <div className="flex items-center justify-between gap-2 border-t border-border px-4 py-2">
        <span className="text-xs text-secondary">
          本页 {options.length} 项可{action}
        </span>
        <DialogTrigger asChild>
          <Button variant="secondary" size="compact">
            <Archive aria-hidden className="size-4" />
            批量{action}
          </Button>
        </DialogTrigger>
      </div>
      <DialogContent variant="regular">
        <DialogHeader>
          <DialogTitle icon={Archive}>批量{manual ? action : "归档异常"}</DialogTitle>
          <DialogDescription>
            {manual
              ? closureNotice
              : "仅移出「需要处理」，保留原始失败、评测结果和费用记录。可搜索「已归档」重新关注。不会重跑或产生费用。"}
          </DialogDescription>
        </DialogHeader>
        <DialogBody>
          {update.isIdle ? (
            <>
              <label className="flex items-center gap-2 border-b border-border pb-2 text-sm">
                <input
                  type="checkbox"
                  checked={!!options.length && chosen.length === options.length}
                  onChange={(e) =>
                    setPicked(e.target.checked ? options.map((item) => item.tag) : [])
                  }
                />
                全选本页可{action}项（{options.length}）
              </label>
              <div>
                {options.map(({ id, tag, title, source }) => (
                  <label
                    key={id}
                    className="flex cursor-pointer items-center gap-3 border-b border-border py-2 text-sm"
                  >
                    <input
                      type="checkbox"
                      checked={picked.includes(tag)}
                      onChange={() =>
                        setPicked((old) =>
                          old.includes(tag) ? old.filter((t) => t !== tag) : [...old, tag],
                        )
                      }
                    />
                    <span className="min-w-0 flex-1">
                      {title}
                      {source && (
                        <span className="block truncate text-xs text-secondary">{source}</span>
                      )}
                    </span>
                    <span className="font-mono text-xs text-secondary">#{id.slice(0, 8)}</span>
                  </label>
                ))}
              </div>
              {chosen.length !== picked.length && <p role="alert">任务已变化，请重新选择。</p>}
            </>
          ) : update.isError ? (
            <p role="alert">
              已确认{action} {confirmed} 项。第 {confirmed + 1}{" "}
              项结果未确认，后续已停止，请刷新列表核对。
            </p>
          ) : (
            <p role="status">
              {update.isPending ? "正在" : "已"}
              {action} {confirmed} / {update.variables.length} 项
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="secondary" disabled={update.isPending}>
              {update.isIdle ? "取消" : "完成"}
            </Button>
          </DialogClose>
          {update.isIdle && (
            <Button
              disabled={!csrfToken || !chosen.length || chosen.length !== picked.length}
              onClick={() => update.mutate(chosen)}
            >
              确认{action} {chosen.length} 项
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
