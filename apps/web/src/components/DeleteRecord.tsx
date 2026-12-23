import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";
import { api, isProblemError } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { useSession } from "../session/SessionProvider";
import { useCloseDetailTab } from "../stores/useCloseDetailTab";
import { BlockedDelete } from "./BlockedDelete";
import { Button } from "./ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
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
  failedAsrAbandonCount = 0,
}: {
  kind: "task" | "live";
  id: string;
  revision: number;
  name: string;
  disabled: boolean;
  blocker: string | null | undefined;
  failedAsrAbandonCount?: number;
}) {
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const closeDetailTab = useCloseDetailTab();
  const [version, setVersion] = useState<number | null>(null);
  const reason = disabled
    ? "正在更新记录或读取失败，请刷新后再试。"
    : blocker === undefined
      ? "暂时无法确认删除条件，请刷新后再试。"
      : blocker;
  const task = kind === "task";
  const abandonable = !task && typeof reason === "string" && failedAsrAbandonCount > 0;
  const listPath = task ? "/tasks" : "/live";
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
            params: {
              path: { session_id: id },
              header,
              ...(abandonable ? { query: { abandon_failed_asr: true } } : {}),
            },
          });
      if (result.response.status !== 204) throw new Error("删除未确认");
    },
    onSuccess: () => {
      closeDetailTab(listPath);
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
  const problem =
    conflict ??
    (remove.isError
      ? stale
        ? "记录已变化，请关闭弹窗并重新核对。"
        : "删除未确认，请检查连接后重试。"
      : null);
  const icon = (
    <>
      <Trash2 aria-hidden />
      <span className="@max-[36rem]:sr-only">删除</span>
    </>
  );
  if (reason && version === null && !abandonable) {
    return (
      <BlockedDelete
        label={"删除" + title}
        reason={reason}
        variant="record"
        onCheck={() => {
          if (!disabled) void client.invalidateQueries({ queryKey: detail });
        }}
      />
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
          className="@max-[36rem]:size-8 @max-[36rem]:px-0"
        >
          {icon}
        </Button>
      </DialogTrigger>
      <DialogContent variant="confirm">
        <DialogHeader>
          <DialogTitle icon={Trash2}>删除{title}？</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            删除后将从列表移除，原详情链接失效并关闭当前记录标签。
            {task
              ? "执行历史和任务结果仍保留。"
              : "本场录播文件将永久删除，逐字稿、时间轴和任务历史仍保留，不影响后续直播监控。"}
          </DialogDescription>
          <div className="my-4 flex items-center gap-3 rounded-lg bg-surface-muted p-3">
            <Trash2 aria-hidden className="size-5 shrink-0 text-danger" />
            <div className="min-w-0">
              <p className="break-all font-medium">{name}</p>
              <p className="mt-1 break-all font-mono text-xs text-secondary">{id}</p>
            </div>
          </div>
          {abandonable && !problem ? (
            <div
              role="alert"
              className="mb-3 rounded-lg border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger"
            >
              本场有 {failedAsrAbandonCount}{" "}
              项失败且未生成逐字稿的转写。确认后将永久放弃这些未转写内容，相关失败任务、证据和审计仍保留，但对应文本无法恢复。
            </div>
          ) : problem ? (
            <p role="alert" className="mb-3 text-sm text-danger">
              {problem}
            </p>
          ) : null}
        </DialogBody>
        <DialogFooter>
          <DialogClose asChild>
            <Button disabled={remove.isPending}>取消</Button>
          </DialogClose>
          <Button
            variant="danger"
            loading={remove.isPending}
            loadingLabel="删除中"
            disabled={(reason !== null && !abandonable) || stale}
            onClick={() => {
              if (version !== null && (!reason || abandonable) && !stale && !remove.isPending)
                remove.mutate(version);
            }}
          >
            {abandonable ? "放弃未转写内容并删除" : "确认删除"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
