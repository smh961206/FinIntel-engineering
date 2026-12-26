import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ProblemError } from "../api/client";
import { discardGlossaryDraft, glossaryEtag, type GlossaryVersion } from "../api/glossary";
import { DraftDiscardAction, DraftDiscardConfirmation } from "../components/DraftDiscard";
import { Dialog, DialogTrigger } from "../components/ui/dialog";
import { newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";

type DiscardRequest = { draft: GlossaryVersion; key: string };

export function DiscardGlossaryDraftButton({
  owner,
  draft,
  editing,
  effect,
  onDiscarded,
  inHistory = false,
}: {
  owner: string | null;
  draft: GlossaryVersion;
  editing: boolean;
  effect: string;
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
        <DraftDiscardAction
          inHistory={inHistory}
          revision={draft.revision}
          disabled={!!reason || discard.isPending}
          title={reason ?? undefined}
        />
      </DialogTrigger>
      <DraftDiscardConfirmation
        revision={request?.draft.revision}
        pending={discard.isPending}
        error={discard.error}
        disabled={
          !request ||
          editing ||
          !request.draft.id ||
          glossaryEtag(request.draft) !== glossaryEtag(draft)
        }
        onConfirm={() => request && discard.mutate(request)}
        effect={effect}
      />
    </Dialog>
  );
}
