import { DiscardDraftButton } from "./DiscardDraftButton";
import { Check, History } from "lucide-react";
import { useState } from "react";
import { usePromptVersions, versionLabels } from "./usePromptVersions";
import { type PromptTemplate, type PromptVersion } from "../api/prompts";
import { Pagination } from "../components/Pagination";
import { ReadFailure } from "../components/ReadFailure";
import { StatusBadge } from "../components/ui/badge";
import {
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "../components/ui/dialog";
import { SegmentedControl } from "../components/ui/segmented-control";
import { InlineLoading } from "../components/ui/skeleton";
import { useCursorPagination } from "../lib/usePagination";
import { cn, formatBeijingTime } from "../lib/utils";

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
  template,
  selectedId,
  editing,
  onChoose,
  onDiscarded,
}: {
  template: PromptTemplate;
  selectedId: string;
  editing: boolean;
  onChoose: (id: string) => void;
  onDiscarded: () => void;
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
  return (
    <DialogContent motion="right-sheet">
      <DialogHeader>
        <DialogTitle icon={History}>版本历史</DialogTitle>
        <DialogDescription>
          {template.name} · {template.key}
        </DialogDescription>
      </DialogHeader>
      <DialogBody>
        <SegmentedControl
          label="历史范围"
          value={archived}
          onChange={setArchived}
          options={[
            [false, "可用版本"],
            [true, "已丢弃"],
          ]}
        />
        {!archived &&
          rows.some((row) => row.state === "draft") &&
          (editing || !template.published_version_id) && (
            <p className="text-xs text-warning">
              {editing ? "请先保存或放弃未保存的修改。" : "尚无发布版，需保留初始草稿。"}
            </p>
          )}
        {archived && <p className="text-xs text-secondary">仅供查看，不能评测、发布或回滚。</p>}
        {versions.isPending ? (
          <InlineLoading label="读取版本历史" />
        ) : versions.isError && !versions.data ? (
          <ReadFailure name="版本历史" retry={() => void versions.refetch()} />
        ) : !rows.length ? (
          <p className="py-6 text-center text-sm text-secondary">
            {archived ? "暂无已丢弃草稿" : "暂无版本"}
          </p>
        ) : (
          <ol aria-label={archived ? "已丢弃草稿" : "版本历史"} key={pagination.page}>
            {rows.map((row) => (
              <li
                key={row.id}
                className="relative pl-5 pb-1 last:pb-0 before:absolute before:inset-y-0 before:left-2 before:w-px before:bg-border first:before:top-5 last:before:bottom-auto last:before:h-5 only:before:hidden"
              >
                <span
                  aria-hidden
                  className={cn(
                    "absolute left-1 top-4 size-2 rounded-full ring-2 ring-surface",
                    row.state === "published"
                      ? "bg-success"
                      : row.state === "draft"
                        ? "bg-warning"
                        : "bg-muted",
                  )}
                />
                {archived ? (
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
                        inHistory
                        template={template}
                        draft={row}
                        editing={editing}
                        onDiscarded={onDiscarded}
                      />
                    )}
                  </div>
                )}
              </li>
            ))}
          </ol>
        )}
      </DialogBody>
      <Pagination {...pagination.controls} />
    </DialogContent>
  );
}
