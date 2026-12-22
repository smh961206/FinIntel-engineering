import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Trash2, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { ProblemError } from "../api/client";
import { discardGlossaryDraft, glossaryEtag, type GlossaryVersion } from "../api/glossary";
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
import { cn, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";

type DiscardRequest = { draft: GlossaryVersion; key: string };

export function DiscardGlossaryDraftButton({
  owner,
  draft,
  editing,
  onDiscarded,
  inHistory = false,
}: {
  owner: string | null;
  draft: GlossaryVersion;
  editing: boolean;
  onDiscarded: () => void;
  inHistory?: boolean;
}) {
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const [request, setRequest] = useState<DiscardRequest | null>(null);

  async function refresh() {
    await client.invalidateQueries({ queryKey: ["glossary", owner] });
  }
  const discard = useMutation({
    mutationFn: ({ draft, key }: DiscardRequest) => discardGlossaryDraft(draft, csrfToken, key),
    onSuccess: async () => {
      setRequest(null);
      onDiscarded();
      await refresh();
    },
    onError: async (error) => {
      if (error instanceof ProblemError && (error.conflict || error.preconditionFailed))
        await refresh();
    },
  });

  if (draft.state !== "draft" || !draft.id) return null;
  const reason = editing ? "请先保存或放弃未保存的修改" : null;
  return (
    <Dialog
      open={!!request}
      onOpenChange={(open) => {
        if (discard.isPending) return;
        if (!open) setRequest(null);
        else if (!editing) {
          discard.reset();
          setRequest({ draft, key: newIdempotencyKey() });
        }
      }}
    >
      <DialogTrigger asChild>
        <Button
          type="button"
          size="compact"
          variant="ghost"
          className={cn(
            "gap-1 px-2 text-danger hover:bg-danger/10 hover:text-danger [&_svg]:size-3.5",
            inHistory ? "mt-1" : "border-danger/25",
          )}
          disabled={!!reason || discard.isPending}
          aria-label={inHistory ? `丢弃 V${draft.revision} 草稿` : "丢弃草稿"}
          title={reason ?? `丢弃草稿 V${draft.revision}`}
        >
          <Trash2 aria-hidden /> {inHistory ? "丢弃" : "丢弃草稿"}
        </Button>
      </DialogTrigger>
      <DialogContent variant="confirm">
        <DialogHeader>
          <DialogTitle icon={TriangleAlert}>丢弃草稿 V{request?.draft.revision}？</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            丢弃后将切回当前发布版或初始词库。草稿快照仍会保留，不能再发布这份草稿。
          </DialogDescription>
          {discard.isError && (
            <p role="alert" className="text-sm text-danger">
              {discard.error.message}
            </p>
          )}
        </DialogBody>
        <DialogFooter>
          <DialogClose asChild>
            <Button disabled={discard.isPending}>取消</Button>
          </DialogClose>
          <Button
            variant="danger"
            loading={discard.isPending}
            disabled={
              !request ||
              editing ||
              !request.draft.id ||
              glossaryEtag(request.draft) !== glossaryEtag(draft)
            }
            onClick={() => request && discard.mutate(request)}
          >
            确认丢弃
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
