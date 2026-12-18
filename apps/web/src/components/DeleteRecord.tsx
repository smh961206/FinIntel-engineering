import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";
import { api, isProblemError } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { useSession } from "../session/SessionProvider";
import { Button } from "./ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "./ui/dialog";

export function DeleteRecord({
  kind,
  id,
  revision,
  name,
  disabled,
  onDeleted,
}: {
  kind: "task" | "live";
  id: string;
  revision: number;
  name: string;
  disabled: boolean;
  onDeleted: () => void;
}) {
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const [version, setVersion] = useState<number | null>(null);
  const task = kind === "task";
  const title = task ? "任务记录" : "直播记录";
  const detail = task ? queryKeys.task(id) : ["live", "detail", id];
  const remove = useMutation({
    retry: false,
    mutationFn: async (expected: number) => {
      const header = {
        "If-Match": '"' + kind + "-revision-" + String(expected) + '"',
        "X-CSRF-Token": csrfToken,
      };
      const result = task
        ? await api.DELETE("/tasks/{id}", { params: { path: { id }, header } })
        : await api.DELETE("/live-sessions/{session_id}", {
            params: { path: { session_id: id }, header },
          });
      if (result.response.status !== 204) throw new Error("删除未确认");
    },
    onSuccess: () => {
      onDeleted();
      client.removeQueries({ queryKey: detail });
      if (task) client.removeQueries({ queryKey: queryKeys.attempts(id) });
      const list = task ? queryKeys.tasks : ["live", "list"];
      client.removeQueries({ queryKey: list, type: "inactive" });
      void client.invalidateQueries({ queryKey: list });
      void client.invalidateQueries({ queryKey: queryKeys.snapshot });
    },
    onError: (error) => {
      if (isProblemError(error) && [404, 409, 412].includes(error.status))
        void client.invalidateQueries({ queryKey: detail });
    },
  });
  const stale =
    (version !== null && version !== revision) ||
    (isProblemError(remove.error) && [404, 409, 412].includes(remove.error.status));
  return (
    <Dialog
      open={version !== null}
      onOpenChange={(open) => {
        if (!remove.isPending) {
          remove.reset();
          setVersion(open ? revision : null);
        }
      }}
    >
      <DialogTrigger asChild>
        <Button
          disabled={disabled}
          variant="danger"
          aria-label={"删除" + title}
          title={"删除" + title}
          className="@max-[32rem]:size-8 @max-[32rem]:px-0"
        >
          <Trash2 aria-hidden />
          <span className="@max-[32rem]:sr-only">删除</span>
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-md">
        <DialogTitle>删除{title}？</DialogTitle>
        <DialogDescription>
          删除后将从列表移除，原详情链接也会失效。
          {task ? "执行历史和任务结果仍保留。" : "录像、逐字稿和时间轴仍保留，不影响后续直播监控。"}
        </DialogDescription>
        <div className="my-4 flex items-center gap-3 rounded-lg bg-surface-muted p-3">
          <Trash2 aria-hidden className="size-5 shrink-0 text-danger" />
          <div className="min-w-0">
            <p className="break-all font-medium">{name}</p>
            <p className="mt-1 break-all font-mono text-xs text-secondary">{id}</p>
          </div>
        </div>
        {stale || remove.isError ? (
          <p role="alert" className="mb-3 text-sm text-danger">
            {stale ? "记录已变化，请关闭弹窗并重新核对。" : "删除未确认，请检查连接后重试。"}
          </p>
        ) : null}
        <div className="flex justify-end gap-2">
          <DialogClose asChild>
            <Button disabled={remove.isPending}>取消</Button>
          </DialogClose>
          <Button
            variant="danger"
            loading={remove.isPending}
            loadingLabel="删除中"
            disabled={disabled || stale}
            onClick={() => {
              if (version !== null && !remove.isPending) remove.mutate(version);
            }}
          >
            确认删除
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
