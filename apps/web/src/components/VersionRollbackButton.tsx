import { useMutation } from "@tanstack/react-query";
import { RotateCcw } from "lucide-react";
import { useId, useRef, useState } from "react";
import { Button } from "./ui/button";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "./ui/dialog";
import { Input } from "./ui/input";
import { newIdempotencyKey } from "../lib/utils";

type Request = { reason: string; key: string };

/**
 * 历史版本回滚的统一入口：填写人工确认说明后，以目标版本快照创建新的发布版本。
 * 写入、幂等键与失败重试留在各业务适配器中，界面与确认语义保持一致。
 */
export function VersionRollbackButton({
  targetRevision,
  effect,
  disabled = false,
  disabledReason,
  onRollback,
}: {
  targetRevision: number;
  effect: string;
  disabled?: boolean;
  disabledReason?: string | undefined;
  onRollback: (reason: string, key: string) => Promise<unknown>;
}) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const hintId = useId();
  const request = useRef<{ fingerprint: string; key: string } | null>(null);
  const rollback = useMutation({
    mutationFn: ({ reason, key }: Request) => onRollback(reason.trim(), key),
    onSuccess: () => {
      request.current = null;
      setOpen(false);
      setReason("");
      rollback.reset();
    },
  });

  function submit() {
    if (!reason.trim() || disabled || rollback.isPending) return;
    const fingerprint = `${targetRevision}:${reason.trim()}`;
    if (request.current?.fingerprint !== fingerprint)
      request.current = { fingerprint, key: newIdempotencyKey() };
    rollback.mutate({ reason: reason.trim(), key: request.current.key });
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (rollback.isPending) return;
        setOpen(next);
        if (!next) {
          setReason("");
          request.current = null;
          rollback.reset();
        }
      }}
    >
      <DialogTrigger asChild>
        <Button
          size="compact"
          disabled={disabled || rollback.isPending}
          aria-describedby={disabled && disabledReason ? hintId : undefined}
        >
          <RotateCcw aria-hidden /> 回滚至此版本
        </Button>
      </DialogTrigger>
      {disabled && disabledReason && (
        <span id={hintId} className="text-xs wrap-anywhere text-secondary">
          {disabledReason}
        </span>
      )}
      <DialogContent variant="form">
        <DialogHeader>
          <DialogTitle icon={RotateCcw}>确认回滚历史版本</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            使用 V{targetRevision} 创建新发布版本，保留历史记录。{effect}
          </DialogDescription>
          <label className="block space-y-1 text-sm">
            <span>人工确认说明</span>
            <Input
              aria-label="人工确认说明"
              autoFocus
              value={reason}
              maxLength={500}
              onChange={(event) => setReason(event.target.value)}
            />
          </label>
          {rollback.isError && (
            <p role="alert" className="text-sm text-danger">
              {rollback.error.message}
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <DialogClose asChild>
            <Button disabled={rollback.isPending}>取消</Button>
          </DialogClose>
          <Button
            variant="primary"
            disabled={!reason.trim() || disabled || rollback.isPending}
            loading={rollback.isPending}
            onClick={submit}
          >
            确认回滚
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
