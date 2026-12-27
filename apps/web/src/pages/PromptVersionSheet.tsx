import { Check } from "lucide-react";
import { useState, type RefObject } from "react";
import { type PromptTemplate, type PromptVersion } from "../api/prompts";
import { VersionHistorySheet } from "../components/VersionHistorySheet";
import { StatusBadge } from "../components/ui/badge";
import { useHistoryDiscard } from "../lib/useHistoryDiscard";
import { useCursorPagination } from "../lib/usePagination";
import { formatBeijingTime } from "../lib/utils";
import { DiscardDraftButton } from "./DiscardDraftButton";
import { usePromptVersions, versionLabels } from "./usePromptVersions";

export function VersionBadge({ version }: { version: PromptVersion }) {
  return (
    <StatusBadge
      tone={
        version.state === "published"
          ? "success"
          : version.state === "draft"
            ? "warning"
            : "neutral"
      }
    >
      {versionLabels[version.state]} V{version.revision}
    </StatusBadge>
  );
}

export function PromptVersionSheet({
  triggerRef,
  template,
  selectedId,
  editing,
  onChoose,
  onDiscarded,
}: {
  triggerRef: RefObject<HTMLButtonElement | null>;
  template: PromptTemplate;
  selectedId: string;
  editing: boolean;
  onChoose: (id: string) => void;
  onDiscarded: (draft: PromptVersion) => void;
}) {
  const [archived, setArchived] = useState(false);
  const versions = usePromptVersions(template.id, archived);
  const pagination = useCursorPagination(
    archived ? "prompt.discarded.page" : "prompt.versions.page",
    template.id,
    versions,
    10,
  );
  const rows = versions.data?.pages[pagination.page]?.items ?? [];
  const latestId = versions.data?.pages[0]?.items[0]?.id;

  const { discarded, markDiscarded } = useHistoryDiscard(true, rows);
  return (
    <VersionHistorySheet
      description={`${template.name} · ${template.key}`}
      archived={archived}
      onArchivedChange={setArchived}
      archivedHint="仅供查看，不能评测、发布或回滚。"
      rows={rows}
      pagination={pagination.controls}
      triggerRef={triggerRef}
      query={versions}
      discarded={discarded}
      beforeList={
        rows.some((row) => row.state === "draft") &&
        (editing || !template.published_version_id) && (
          <p className="text-xs text-warning">
            {editing ? "请先保存或放弃未保存的修改。" : "尚无发布版，需保留初始草稿。"}
          </p>
        )
      }
    >
      {(row) =>
        archived ? (
          <details className="rounded-md border border-border p-2 text-sm">
            <summary className="cursor-pointer wrap-anywhere">
              <VersionBadge version={row} />
              <span className="ml-2 text-xs text-secondary">
                {formatBeijingTime(row.created_at)}
              </span>
              <span className="mt-1 block">{row.change_reason}</span>
            </summary>
            <pre className="mt-2 max-h-72 overflow-auto rounded-md bg-surface-muted p-3 text-xs whitespace-pre-wrap wrap-anywhere">
              {row.body}
            </pre>
          </details>
        ) : (
          <div className="flex items-start gap-1">
            <button
              type="button"
              aria-pressed={row.id === selectedId}
              onClick={() => onChoose(row.id)}
              className="min-w-0 flex-1 rounded-md border border-transparent p-2 text-left hover:bg-surface-muted aria-pressed:border-accent/30 aria-pressed:bg-accent/5"
            >
              <span className="flex flex-wrap items-center gap-1.5">
                <VersionBadge version={row} />
                {row.id === latestId && row.state === "draft" && (
                  <span className="text-xs text-secondary">最新</span>
                )}
                {selectedId === row.id && <Check className="ml-auto size-4 text-accent" />}
              </span>
              {row.change_reason && (
                <span className="mt-1 block text-sm wrap-anywhere text-ink">
                  {row.change_reason}
                </span>
              )}
              <time
                dateTime={row.created_at}
                className="mt-1 block text-xs text-secondary tabular-nums"
              >
                {formatBeijingTime(row.created_at)}
              </time>
            </button>
            {row.state === "draft" && (
              <DiscardDraftButton
                historySelection={selectedId}
                template={template}
                draft={row}
                editing={editing}
                onDiscarded={(draft) => {
                  markDiscarded(draft.revision);
                  onDiscarded(draft);
                }}
              />
            )}
          </div>
        )
      }
    </VersionHistorySheet>
  );
}
