import { Trash2, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "../lib/utils";
import { Button, type ButtonProps } from "./ui/button";
import {
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "./ui/dialog";

export function DraftDiscardAction({
  revision,
  inHistory = false,
  title,
  ...props
}: ButtonProps & { revision: number; inHistory?: boolean }) {
  return (
    <Button
      {...props}
      type="button"
      size="compact"
      variant="ghost"
      className={cn(
        "gap-1 px-2 text-danger hover:bg-danger/10 hover:text-danger [&_svg]:size-3.5",
        inHistory ? "mt-1" : "border-danger/25",
      )}
      aria-label={inHistory ? `丢弃 V${revision} 草稿` : "丢弃草稿"}
      title={title ?? `丢弃草稿 V${revision}`}
    >
      <Trash2 aria-hidden /> {inHistory ? "丢弃" : "丢弃草稿"}
    </Button>
  );
}

export function DraftDiscardConfirmation({
  revision,
  effect,
  retention = "草稿快照仍会保留，不能再发布这份草稿。",
  children,
  pending,
  disabled,
  error,
  onConfirm,
}: {
  revision: number | undefined;
  effect: string;
  retention?: string;
  children?: ReactNode;
  pending: boolean;
  disabled: boolean;
  error: Error | null;
  onConfirm: () => void;
}) {
  return (
    <DialogContent variant="confirm">
      <DialogHeader>
        <DialogTitle icon={TriangleAlert}>丢弃草稿 V{revision}？</DialogTitle>
      </DialogHeader>
      <DialogBody>
        <DialogDescription>
          {effect}
          {retention}
        </DialogDescription>
        {children}
        {error && (
          <p role="alert" className="text-sm text-danger">
            {error.message}
          </p>
        )}
      </DialogBody>
      <DialogFooter>
        <DialogClose asChild>
          <Button disabled={pending}>取消</Button>
        </DialogClose>
        <Button
          variant="danger"
          loading={pending}
          disabled={disabled || revision === undefined}
          onClick={onConfirm}
        >
          确认丢弃
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}
