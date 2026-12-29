import { useIsMutating } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Button } from "../../components/ui/button";
import { Dialog, DialogContent, DialogTrigger } from "../../components/ui/dialog";

export function CredentialDialog({
  target,
  name,
  primary,
  children,
}: {
  target: string;
  name?: string | undefined;
  primary?: boolean;
  children: (finish: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const saving = useIsMutating({ mutationKey: ["service-credential", target] }) > 0;
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!saving) setOpen(next);
      }}
    >
      <DialogTrigger asChild>
        <Button
          size="compact"
          className="pointer-coarse:min-h-11"
          variant="secondary"
          data-service-target={target}
          aria-label={name ? name + " 管理密钥" : "管理密钥"}
        >
          {primary ? "配置" : "管理"}
        </Button>
      </DialogTrigger>
      {open && (
        <DialogContent
          motion="right-sheet"
          className="w-full sm:w-[30rem]"
          onInteractOutside={(event) => event.preventDefault()}
        >
          {children(() => setOpen(false))}
        </DialogContent>
      )}
    </Dialog>
  );
}
