import { Archive } from "lucide-react";
import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { queryKeys } from "../api/queryKeys";
import { reviewTaskException, type Task } from "../api/tasks";
import { useSession } from "../session/SessionProvider";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
  DialogClose,
} from "../components/ui/dialog";

export const closureNotice =
  "本次调用结果尚未确认，费用已按上限估算入账。结案后不再提醒，保留原始失败、费用及调用记录。不会重跑或产生额外费用。可搜索「已人工结案」重新关注。";

export function TaskExceptionReview({ task }: { task: Task }) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const manual = !!task.context?.closure_tag;
  const archived = manual
    ? task.context?.reconciliation_kind === "CLOSED"
    : !!task.context?.archived;
  const tag = task.context?.closure_tag ?? task.context?.review_tag;
  const action = archived ? "重新关注" : manual ? "人工结案" : "归档异常";
  const update = useMutation({
    retry: false,
    mutationFn: (token: string) =>
      reviewTaskException(task.id, !archived, token, csrfToken, manual),
    onSuccess: () => setOpen(false),
    onSettled: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: queryKeys.task(task.id) }),
        client.invalidateQueries({ queryKey: queryKeys.tasks }),
      ]);
    },
  });
  if (!tag) return null;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!update.isPending) {
          setOpen(next);
          update.reset();
        }
      }}
    >
      <DialogTrigger asChild>
        <Button variant="secondary" size="compact">
          {action}
        </Button>
      </DialogTrigger>
      <DialogContent variant="confirm">
        <DialogHeader>
          <DialogTitle icon={Archive}>{action}</DialogTitle>
          <DialogDescription>
            任务 #{task.id.slice(0, 8)}{" "}
            {manual && !archived ? (
              closureNotice
            ) : (
              <>
                {" "}
                {archived
                  ? "将重新列入需要处理。"
                  : "将从需要处理的统计中移除，可搜索「已归档」重新关注。"}
                原始失败和材料缺口仍会保留。此操作不会删除媒体、重跑或产生费用。
              </>
            )}
          </DialogDescription>
        </DialogHeader>
        {update.isError && (
          <p role="alert" className="text-sm text-danger">
            未确认变更，请关闭对话框并刷新任务后核对。
          </p>
        )}
        <div className="flex justify-end gap-2">
          <DialogClose asChild>
            <Button disabled={update.isPending} variant="secondary">
              取消
            </Button>
          </DialogClose>
          <Button
            disabled={update.isPending || update.isError || !csrfToken}
            onClick={() => update.mutate(tag)}
          >
            确认{action}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
