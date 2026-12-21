import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Trash2, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { ProblemError } from "../api/client";
import { discardPromptDraft, type PromptTemplate, type PromptVersion } from "../api/prompts";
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
import { historyKey } from "./usePromptVersions";

type DiscardRequest = { draft: PromptVersion; publishedId: string; key: string };

export function DiscardDraftButton({
  template,
  draft,
  editing,
  onDiscarded,
  inHistory = false,
}: {
  template: PromptTemplate;
  draft: PromptVersion;
  editing: boolean;
  onDiscarded: () => void;
  inHistory?: boolean;
}) {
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
            丢弃后将切回当前发布版。草稿和评测记录仍会保留，不能再发布这份草稿。已开始的评测会继续运行。
          </DialogDescription>
          <p className="text-sm wrap-anywhere">
            {template.name} · {request?.draft.change_reason}
          </p>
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
              request.publishedId !== publishedId ||
              request.draft.etag !== draft.etag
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
