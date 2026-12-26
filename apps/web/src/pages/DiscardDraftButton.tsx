import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ProblemError } from "../api/client";
import { discardPromptDraft, type PromptTemplate, type PromptVersion } from "../api/prompts";
import { DraftDiscardAction, DraftDiscardConfirmation } from "../components/DraftDiscard";
import { Dialog, DialogTrigger } from "../components/ui/dialog";
import { discardEffect } from "../lib/useHistoryDiscard";
import { newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { historyKey } from "./usePromptVersions";

type DiscardRequest = { draft: PromptVersion; publishedId: string; key: string };

export function DiscardDraftButton({
  template,
  draft,
  editing,
  onDiscarded,
  historySelection,
}: {
  template: PromptTemplate;
  draft: PromptVersion;
  editing: boolean;
  onDiscarded: (draft: PromptVersion) => void;
  historySelection?: string;
}) {
  const inHistory = historySelection !== undefined;
  const client = useQueryClient();
  const { csrfToken } = useSession();
  const [request, setRequest] = useState<DiscardRequest | null>(null);
  const publishedId = template.published_version_id;

  async function refresh() {
    await Promise.all([
      client.invalidateQueries({ queryKey: historyKey(template.id) }),
      client.invalidateQueries({ queryKey: ["prompts"], exact: true }),
      client.invalidateQueries({ queryKey: ["prompt-version", draft.id] }),
    ]);
  }
  const discard = useMutation({
    mutationFn: ({ draft, publishedId, key }: DiscardRequest) =>
      discardPromptDraft(draft, { expected_published_version_id: publishedId }, csrfToken, key),
    onSuccess: async (_, { draft }) => {
      setRequest(null);
      onDiscarded(draft);
      await refresh();
    },
    onError: async (error) => {
      if (error instanceof ProblemError && (error.conflict || error.preconditionFailed))
        await refresh();
    },
  });

  if (draft.state !== "draft") return null;
  const reason = editing
    ? "请先保存或放弃未保存的修改"
    : !publishedId
      ? "尚无发布版，需保留初始草稿"
      : null;
  return (
    <Dialog
      open={!!request}
      onOpenChange={(open) => {
        if (discard.isPending) return;
        if (!open) setRequest(null);
        else if (publishedId && !editing) {
          discard.reset();
          setRequest({ draft, publishedId, key: newIdempotencyKey() });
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
          request.publishedId !== publishedId ||
          request.draft.etag !== draft.etag
        }
        onConfirm={() => request && discard.mutate(request)}
        effect={discardEffect(!inHistory || historySelection === draft.id)}
        retention="草稿和评测记录仍会保留，不能再发布这份草稿。已开始的评测会继续运行。"
      >
        <p className="text-sm wrap-anywhere">
          {template.name} · {request?.draft.change_reason}
        </p>
      </DraftDiscardConfirmation>
    </Dialog>
  );
}
