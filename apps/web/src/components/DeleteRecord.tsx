import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useId, useState } from "react";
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
  blocker,
  onDeleted,
}: {
  kind: "task" | "live";
  id: string;
  revision: number;
  name: string;
  disabled: boolean;
  blocker: string | null | undefined;
  onDeleted: () => void;
}) {
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const [version, setVersion] = useState<number | null>(null);
  const [hint, setHint] = useState(false);
  const hintId = useId();
  const reason = disabled
    ? "正在更新记录或读取失败，请刷新后再试。"
    : blocker === undefined
      ? "暂时无法确认删除条件，请刷新后再试。"
      : blocker;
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
  const conflict =
    isProblemError(remove.error) && remove.error.status === 409 ? remove.error.message : null;
  const icon = (
    <>
      <Trash2 aria-hidden />
      <span className="@max-[32rem]:sr-only">删除</span>
    </>
  );
  if (reason && version === null) {
    return (
      <div className="relative" onMouseLeave={() => setHint(false)}>
        <Button
          type="button"
          aria-label={"删除" + title}
          aria-disabled="true"
          aria-describedby={hintId}
          className="cursor-help text-muted hover:border-border @max-[32rem]:size-8 @max-[32rem]:px-0"
          onMouseEnter={() => setHint(true)}
          onFocus={() => setHint(true)}
          onBlur={() => setHint(false)}
          onKeyDown={(e) => {
            if (e.key === "Escape") setHint(false);
          }}
          onClick={() => {
            setHint(true);
            if (!disabled) void client.invalidateQueries({ queryKey: detail });
          }}
        >
          {icon}
        </Button>
        <div
          id={hintId}
          role="tooltip"
          hidden={!hint}
          className="absolute top-full right-0 z-20 mt-2 w-56 max-w-[80vw] rounded-lg border border-border bg-surface px-3 py-2 text-xs leading-5 text-secondary shadow-md"
        >
          {reason}
        </div>
      </div>
    );
  }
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
          {icon}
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
        {reason || stale || remove.isError ? (
          <p role="alert" className="mb-3 text-sm text-danger">
            {reason ??
              conflict ??
              (stale ? "记录已变化，请关闭弹窗并重新核对。" : "删除未确认，请检查连接后重试。")}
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
            disabled={reason !== null || stale}
            onClick={() => {
              if (version !== null && !reason && !stale && !remove.isPending)
                remove.mutate(version);
            }}
          >
            确认删除
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
