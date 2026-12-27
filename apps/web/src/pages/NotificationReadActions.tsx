import { MailCheck } from "lucide-react";
import { useRef, type RefObject } from "react";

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
  readAll,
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
  readAll: () => void;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const canClear = selected > 0;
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
      <Dialog>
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
            <DialogDescription>
              将「{scopeLabel}」范围内所有页面的未读通知标为已读，包括尚未加载的页面。
            </DialogDescription>
            <p className="text-sm text-secondary">
              只处理本次提交时的未读通知。之后新到的通知和新发生的提醒仍为未读。标为已读不会解除异常。
            </p>
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button>取消</Button>
            </DialogClose>
            <DialogClose asChild>
              <Button
                variant="primary"
                disabled={disabled || canClear || disableAll}
                onClick={readAll}
              >
                确认全部已读
              </Button>
            </DialogClose>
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
