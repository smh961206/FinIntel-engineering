import { MailCheck } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";

import type { NoticeBatch } from "../api/notifications";
import { Button } from "../components/ui/button";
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
} from "../components/ui/dialog";

export function NotificationReadActions({
  group,
  scopeLabel,
  selected,
  available,
  disabled,
  disableAll = false,
  selectPage,
  clear,
  readSelected,
  all,
}: {
  group: RefObject<HTMLDivElement | null>;
  scopeLabel: string;
  selected: number;
  available: number;
  disabled: boolean;
  disableAll?: boolean;
  selectPage: () => void;
  clear: () => void;
  readSelected: () => void;
  all: {
    batch: NoticeBatch | "preparing" | undefined;
    start: () => void;
    confirm: () => void;
    cancel: () => void;
    canConfirm: boolean;
  };
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const canClear = selected > 0;
  const frozen = all.batch === "preparing" ? undefined : all.batch;
  const expires = frozen ? Date.parse(frozen.expires_at) : NaN;
  const [checkedAt, setCheckedAt] = useState(() => Date.now());
  useEffect(() => {
    if (!Number.isFinite(expires)) return;
    const now = Date.now();
    setCheckedAt(now);
    if (expires <= now) return;
    const timer = window.setTimeout(
      () => setCheckedAt(Date.now()),
      Math.min(expires - now, 2147483647),
    );
    return () => window.clearTimeout(timer);
  }, [expires]);
  const expired = !Number.isFinite(expires) || expires <= checkedAt;
  return (
    <div
      ref={group}
      role="group"
      tabIndex={-1}
      aria-label="通知已读操作"
      className="flex min-w-0 flex-wrap items-center gap-2 border-b border-border px-4 py-2"
    >
      <Button
        size="compact"
        variant="ghost"
        disabled={disabled || !available}
        onClick={canClear ? clear : selectPage}
      >
        {canClear ? "取消选择" : "全选本页未读"}
      </Button>
      <span role="status" className="text-xs tabular-nums text-secondary">
        已选 {selected} 条
      </span>
      <Button
        size="compact"
        variant="primary"
        disabled={disabled || !selected}
        onClick={() => {
          group.current?.focus();
          readSelected();
        }}
      >
        批量已读
      </Button>
      <Dialog
        open={all.batch !== undefined}
        onOpenChange={(open) => (open ? all.start() : all.cancel())}
      >
        <DialogTrigger asChild>
          <Button
            ref={trigger}
            className="ml-auto"
            size="compact"
            disabled={disabled || canClear || disableAll}
          >
            <MailCheck aria-hidden />
            全部已读
          </Button>
        </DialogTrigger>
        <DialogContent
          variant="confirm"
          onCloseAutoFocus={(event) => {
            if (trigger.current?.disabled) {
              event.preventDefault();
              group.current?.focus();
            }
          }}
        >
          <DialogHeader>
            <DialogTitle icon={MailCheck}>确认全部已读</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription role="status">
              {!frozen
                ? `正在固定「${scopeLabel}」范围内所有页面的未读通知…`
                : `已固定「${scopeLabel}」范围内所有页面的 ${frozen.total} 条未读通知，包括尚未加载的页面。`}
            </DialogDescription>
            {frozen && (
              <p className="text-sm text-secondary">
                {expired
                  ? "本批次已失效，请取消后重新获取范围。"
                  : !all.canConfirm
                    ? "通知范围或权限已变化，请取消后重新核对。"
                    : frozen.total === 0
                      ? "此范围暂无未读通知，未作更改。"
                      : "只处理以上通知。范围固定后新到的通知和新发生的提醒仍为未读。标为已读不会解除异常。"}
              </p>
            )}
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button>取消</Button>
            </DialogClose>
            <Button
              variant="primary"
              disabled={!frozen?.total || expired || !all.canConfirm}
              onClick={() => {
                // 休眠后计时器可能尚未触发，再查一次时间。
                const now = Date.now();
                if (now >= expires) setCheckedAt(now);
                else all.confirm();
              }}
            >
              确认全部已读
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export function NotificationReadChoice({
  title,
  checked,
  disabled,
  onChange,
}: {
  title: string;
  checked: boolean;
  disabled: boolean;
  onChange: () => void;
}) {
  return (
    <label className="inline-flex size-9 cursor-pointer items-center justify-center self-start rounded-control hover:bg-surface-muted has-disabled:cursor-not-allowed">
      <input
        type="checkbox"
        aria-label={`选择通知：${title}`}
        className="size-4 cursor-pointer accent-accent disabled:cursor-not-allowed"
        checked={checked}
        disabled={disabled}
        onChange={onChange}
      />
    </label>
  );
}
