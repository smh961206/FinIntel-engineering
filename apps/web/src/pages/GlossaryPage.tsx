import { DraftRecovery } from "../components/DraftRecovery";
import { EmptyState } from "../components/states";
import { useSaveShortcut } from "../lib/useSaveShortcut";
import { SearchInput } from "../components/ui/search-input";
import { PanelTitle } from "../components/PanelHeader";
import { VersionedEditorHeader } from "../components/VersionedEditorHeader";
import { VersionHistorySheet } from "../components/VersionHistorySheet";
import { useHistoryDiscard, discardEffect } from "../lib/useHistoryDiscard";
import { VersionHistoryTag } from "../components/VersionHistoryTag";
import { VersionRollbackButton } from "../components/VersionRollbackButton";
import { measureEditor, measureToolbar } from "../lib/stickyOffset";
import { Pagination } from "../components/Pagination";
import { usePagination } from "../lib/usePagination";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  TriangleAlert,
  Send,
  BookOpenText,
  ListTree,
  Pencil,
  Plus,
  Trash2,
  Save,
  Check,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useLocation, useParams } from "react-router-dom";
import {
  listGlossaryVersions,
  publishGlossary,
  readGlossary,
  readGlossaryVersion,
  rollbackGlossary,
  saveGlossary,
  type Glossary,
  type GlossaryTerm,
  type GlossaryVersion,
} from "../api/glossary";
import { PageHeader } from "../components/PageHeader";
import { ReadFailure } from "../components/ReadFailure";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { StatusBadge } from "../components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
  DialogClose,
} from "../components/ui/dialog";
import { InlineLoading } from "../components/ui/skeleton";
import { PanelLoading } from "../components/Loading";
import { formatBeijingTime, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { useTabState } from "../stores/tabState";
import { useGlossarySelection, useTermFocus } from "./useGlossaryPosition";
import { GlossaryScope } from "./GlossaryScope";
import { DiscardGlossaryDraftButton } from "./DiscardGlossaryDraftButton";

const versionsKey = (owner: string | null) => ["glossary", owner, "versions"] as const;
const currentKey = (owner: string | null) => ["glossary", owner, "current"] as const;
const statusLabels = {
  seed: "初始词库",
  draft: "草稿",
  published: "已发布",
  retired: "历史版本",
  discarded: "已丢弃",
};
const emptyTerm: GlossaryTerm = { term: "", cues: [], approved_aliases: [] };
const pageSize = 50;

type WorkingCopy = {
  base: string | null;
  terms: GlossaryTerm[];
  saved: GlossaryVersion | null;
  counts?: Glossary["call_counts"];
  dirty: boolean;
  key: string;
};

function splitTerms(value: string) {
  return [
    ...new Set(
      value
        .split(/[,，\n、;；]/)
        .map((item) => item.trim())
        .filter(Boolean),
    ),
  ];
}

function conflictAliases(terms: GlossaryTerm[]) {
  const canonical = new Set(terms.map((item) => item.term));
  const targets = new Map<string, Set<string>>();
  for (const item of terms) {
    for (const alias of item.approved_aliases) {
      const names = targets.get(alias) ?? new Set<string>();
      names.add(item.term);
      targets.set(alias, names);
    }
  }
  return new Set(
    [...targets]
      .filter(([alias, names]) => canonical.has(alias) || names.size > 1)
      .map(([alias]) => alias),
  );
}

function TermDialog({
  item,
  terms,
  onClose,
  onCloseAutoFocus,
  onSave,
}: {
  item: GlossaryTerm;
  terms: GlossaryTerm[];
  onClose: () => void;
  onCloseAutoFocus: (event: Event) => void;
  onSave: (term: GlossaryTerm) => void;
}) {
  const [name, setName] = useState(item.term);
  const [cues, setCues] = useState(item.cues.join("，"));
  const [aliases, setAliases] = useState(item.approved_aliases.join("，"));
  const parsed = {
    term: name.trim(),
    cues: splitTerms(cues),
    approved_aliases: splitTerms(aliases),
  };
  const duplicate = terms.some((term) => term.term === parsed.term && term.term !== item.term);
  const invalid =
    !parsed.term ||
    duplicate ||
    parsed.approved_aliases.includes(parsed.term) ||
    parsed.term.length > 128 ||
    parsed.cues.length > 64 ||
    parsed.approved_aliases.length > 20 ||
    [...parsed.cues, ...parsed.approved_aliases].some((value) => value.length > 128);
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent variant="form" onCloseAutoFocus={onCloseAutoFocus}>
        <DialogHeader>
          <DialogTitle icon={item.term ? Pencil : Plus}>
            {item.term ? "编辑词条" : "新增词条"}
          </DialogTitle>
        </DialogHeader>
        <form
          className="flex min-h-0 flex-1 flex-col"
          onSubmit={(event) => {
            event.preventDefault();
            if (!invalid) onSave(parsed);
          }}
        >
          <DialogBody>
            <DialogDescription>
              关联词辅助召回，核准错词可作为保守自动校对的依据。
            </DialogDescription>
            <label className="grid gap-2 text-sm font-medium">
              标准词
              <Input
                autoFocus
                value={name}
                maxLength={128}
                required
                onChange={(event) => setName(event.target.value)}
                placeholder="例如：融资融券"
              />
            </label>
            <label className="grid gap-2 text-sm font-medium">
              关联词、简称
              <Input
                value={cues}
                onChange={(event) => setCues(event.target.value)}
                placeholder="融资，融券，两融"
              />
              <span className="text-xs font-normal text-muted">用逗号分隔，用于上下文召回。</span>
            </label>
            <label className="grid gap-2 text-sm font-medium">
              核准错词
              <Input
                value={aliases}
                onChange={(event) => setAliases(event.target.value)}
                placeholder="融资容券，融资融劵"
              />
              <span className="text-xs font-normal text-muted">
                仅填写确定的识别错误，仍需通过校对保护规则。
              </span>
            </label>
            {duplicate ? (
              <p role="alert" className="text-sm text-danger">
                标准词已存在。
              </p>
            ) : parsed.approved_aliases.includes(parsed.term) ? (
              <p role="alert" className="text-sm text-danger">
                错词不能与标准词相同。
              </p>
            ) : invalid && parsed.term ? (
              <p role="alert" className="text-sm text-danger">
                词条数量或长度超出限制。
              </p>
            ) : null}
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button">取消</Button>
            </DialogClose>
            <Button variant="primary" type="submit" disabled={invalid}>
              确认
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function TokenList({ values, conflicts }: { values: string[]; conflicts?: Set<string> }) {
  if (!values.length) return <span className="text-muted">—</span>;
  return (
    <div className="flex flex-wrap gap-1">
      {values.map((value) => (
        <span
          key={value}
          className={
            conflicts?.has(value)
              ? "rounded border border-warning/30 bg-warning/10 px-1.5 py-0.5 text-xs text-warning"
              : "rounded border border-border bg-surface-muted px-1.5 py-0.5 text-xs text-secondary"
          }
          title={conflicts?.has(value) ? "映射冲突，不自动采纳" : undefined}
        >
          {value}
        </span>
      ))}
    </div>
  );
}

function DiscardedGlossaryVersion({ version }: { version: GlossaryVersion }) {
  const [open, setOpen] = useState(false);
  const detail = useQuery({
    queryKey: ["glossary", "version", version.id],
    queryFn: () => {
      if (!version.id) throw new Error("词库版本不存在");
      return readGlossaryVersion(version.id);
    },
    enabled: open && !!version.id,
  });
  return (
    <details
      className="rounded-md border border-border p-2 text-sm"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary className="cursor-pointer wrap-anywhere">
        <StatusBadge tone="neutral">
          {statusLabels.discarded} V{version.revision}
        </StatusBadge>
        {version.created_at && (
          <span className="ml-2 text-xs text-secondary">
            {formatBeijingTime(version.created_at)}
          </span>
        )}
      </summary>
      {detail.isPending ? (
        <InlineLoading label="读取已丢弃草稿" />
      ) : detail.isError ? (
        <ReadFailure name="已丢弃草稿" retry={() => void detail.refetch()} />
      ) : (
        <ul className="mt-2 max-h-72 space-y-1 overflow-auto rounded-md bg-surface-muted p-3 text-xs">
          {detail.data.terms.map((term) => (
            <li key={term.term} className="wrap-anywhere">
              {term.term}
              {term.approved_aliases.length > 0 && (
                <span className="text-secondary"> · {term.approved_aliases.join("、")}</span>
              )}
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

function GlossaryEditor({ owner }: { owner: string | null }) {
  const { csrfToken, isCurrentSession } = useSession();
  const client = useQueryClient();
  const current = useQuery({
    queryKey: currentKey(owner),
    queryFn: ({ signal }) => readGlossary(owner, signal),
  });
  const history = useQuery({
    queryKey: versionsKey(owner),
    queryFn: ({ signal }) => listGlossaryVersions(owner, signal),
  });
  const global = useQuery({
    queryKey: currentKey(null),
    queryFn: ({ signal }) => readGlossary(null, signal),
    enabled: owner !== null,
  });
  const saveButton = useSaveShortcut();
  const scope = owner ?? "global";
  const [local, setCopy] = useTabState<WorkingCopy | null>(`glossary-copy:${scope}`, null);
  // 本机选中的已保存草稿只用于定位。重新进入词库时须以服务端当前可读的内容为准。
  const [restoredKey] = useState(() => local?.key);
  const restoreId = local && local.key === restoredKey && !local.dirty ? local.saved?.id : null;
  const restored = useQuery({
    queryKey: ["glossary", owner, "restore", restoreId],
    enabled: !!restoreId && current.isSuccess,
    refetchOnMount: "always",
    queryFn: ({ signal }) => {
      if (!restoreId) throw new Error("没有可核对的草稿");
      return readGlossaryVersion(restoreId, signal);
    },
  });
  const record = restored.data;
  const verified =
    restoreId &&
    restored.isSuccess &&
    record?.id === restoreId &&
    record.creator_id === owner &&
    record.state === "draft" &&
    record.revision === local?.saved?.revision &&
    record.base_version_id === local.base;
  const copy = !restoreId
    ? local
    : verified
      ? { ...local, terms: record.terms, counts: record.call_counts, saved: record }
      : null;
  const [search, setSearch] = useTabState(`glossary-search:${scope}`, "");
  const [editing, setEditing] = useState<GlossaryTerm | null>(null);
  const [removing, setRemoving] = useState<GlossaryTerm | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const historyTrigger = useRef<HTMLButtonElement>(null);
  const [archivedHistory, setArchivedHistory] = useState(false);
  const [preview, setPreview] = useState<Glossary | null>(null);
  const [confirmPublish, setConfirmPublish] = useState(false);
  const [confirmDiscard, setConfirmDiscard] = useState<(() => void) | null>(null);
  const [publishKey, setPublishKey] = useState(newIdempotencyKey);
  const [notice, setNotice] = useState("");
  const active = current.data;
  const counts = new Map([
    ...Object.entries(copy?.counts ?? {}),
    ...Object.entries(active?.call_counts ?? {}),
  ]);
  const terms = preview?.terms ?? copy?.terms ?? active?.terms ?? [];
  const work = copy ? copy.base : (active?.id ?? null);
  const stale = copy !== null && copy.base !== (active?.id ?? null);
  const saved = copy?.saved;
  const displayed = preview ?? saved ?? active;
  const saving = useMutation({
    mutationKey: ["save-draft", `glossary-copy:${scope}`],
    mutationFn: (working: WorkingCopy) =>
      saveGlossary(
        { creator_id: owner, base_version_id: working.base, terms: working.terms },
        csrfToken,
        working.key,
      ),
    onSuccess: (version) => {
      if (!isCurrentSession()) return;
      setCopy({
        base: version.base_version_id,
        terms: version.terms,
        saved: version,
        counts: copy?.counts,
        dirty: false,
        key: newIdempotencyKey(),
      });
      setNotice(`草稿 V${version.revision} 已保存`);
      void client.invalidateQueries({ queryKey: versionsKey(owner) });
    },
  });
  const publishing = useMutation({
    mutationFn: (version: GlossaryVersion) => publishGlossary(version, csrfToken, publishKey),
    onSuccess: async () => {
      if (!isCurrentSession()) return;
      await client.invalidateQueries({ queryKey: ["glossary", owner] });
      if (!isCurrentSession()) return;
      setCopy(null);
      setConfirmPublish(false);
      setNotice("词库已发布");
      setPublishKey(newIdempotencyKey());
    },
  });
  const loadingVersion = useMutation({
    mutationFn: (id: string) => readGlossaryVersion(id),
    onSuccess: (version: Glossary) => {
      if (!isCurrentSession()) return;
      if (version.state === "retired") {
        setPreview(version);
        setCopy(null);
      } else if (version.state === "draft") {
        setPreview(null);
        setCopy({
          base: version.base_version_id ?? active?.id ?? null,
          terms: version.terms,
          counts: version.call_counts,
          saved: version,
          dirty: false,
          key: newIdempotencyKey(),
        });
      } else {
        setPreview(null);
        setCopy(null);
      }
      setShowHistory(false);
      setSearch("");
      setNotice("");
    },
  });
  async function rollbackVersion(reason: string, key: string) {
    if (!preview?.id || !active?.id) throw new Error("历史版本或当前发布词库不存在");
    const target = preview;
    await rollbackGlossary(
      target,
      { expected_published_version_id: active.id, reason },
      csrfToken,
      key,
    );
    if (!isCurrentSession()) return;
    await client.invalidateQueries({ queryKey: ["glossary", owner] });
    if (!isCurrentSession()) return;
    setPreview(null);
    setCopy(null);
    setNotice(`已回滚至 V${target.revision}`);
  }
  const busy = saving.isPending || publishing.isPending || loadingVersion.isPending;
  const locked = busy || preview !== null;
  const conflicts = conflictAliases(owner ? [...(global.data?.terms ?? []), ...terms] : terms);
  const selection = useGlossarySelection(scope, displayed?.id ?? work ?? "seed");
  const {
    panel: termPanel,
    add: addTerm,
    remember: rememberTrigger,
    restore: restoreTermFocus,
  } = useTermFocus();
  const normalized = search.trim().toLocaleLowerCase();
  const filtered = terms.filter((term) =>
    [term.term, ...term.cues, ...term.approved_aliases].some((value) =>
      value.toLocaleLowerCase().includes(normalized),
    ),
  );
  const pagination = usePagination(
    filtered,
    // 同一应用标签可以切换多个词库。加载时尚未取得版本，不能清掉已保存的页码。
    active && (!restoreId || verified) ? `glossary.terms.page:${scope}` : "glossary.terms.pending",
    JSON.stringify([search, preview?.id ?? work]),
    pageSize,
  );
  const termOffset = pagination.controls.page * pageSize;
  const historyItems = (history.data?.items ?? []).filter((item) =>
    archivedHistory ? item.state === "discarded" : item.state !== "discarded",
  );
  const historyPagination = usePagination(
    historyItems,
    archivedHistory ? "glossary.discarded.page" : "glossary.history.page",
    owner ?? "global",
    10,
  );
  const { discarded, markDiscarded } = useHistoryDiscard(showHistory, historyPagination.items);
  const selectedId = preview?.id ?? saved?.id ?? (copy ? null : (active?.id ?? null));
  const changeTerms = (next: GlossaryTerm[]) => {
    if (preview) return;
    setCopy({
      base: work,
      counts: copy?.counts,
      terms: next,
      saved: null,
      dirty: true,
      key: newIdempotencyKey(),
    });
    saving.reset();
    setNotice("");
  };
  const discardThen = (action: () => void) => {
    if (copy?.dirty) setConfirmDiscard(() => action);
    else action();
  };
  const failure = saving.error ?? publishing.error ?? loadingVersion.error;
  if (current.isPending) return <PanelLoading label="正在读取词库" />;
  if (!active)
    return (
      <ReadFailure
        name="词库工程"
        retry={() => {
          void current.refetch();
        }}
        retrying={current.isFetching}
        message={current.error.message}
      />
    );
  if (restoreId && (!verified || !restored.isFetchedAfterMount)) {
    return (
      <DraftRecovery
        pending={current.isSuccess && (restored.isFetching || restored.isPending)}
        destination="词库"
        retry={() => void (current.isSuccess ? restored.refetch() : current.refetch())}
        onReturn={() => setCopy(null)}
      />
    );
  }
  const selectedVersion = displayed ?? active;
  const fallback = active.state === "seed" ? "初始词库" : "当前发布版";

  function afterDiscard(version: GlossaryVersion) {
    if (!isCurrentSession()) return;
    if (showHistory) markDiscarded(version.revision);
    if (selectedId !== version.id) return;
    setCopy(null);
    setSearch("");
    setNotice(showHistory ? "" : `已丢弃草稿 V${version.revision}`);
  }

  return (
    <section className="space-y-4">
      <div ref={measureEditor} className="editor-toolbar surface-panel p-4">
        <VersionedEditorHeader
          icon={BookOpenText}
          title={owner ? "博主专用词库" : "全局词库"}
          badges={
            <>
              <VersionHistoryTag
                ref={historyTrigger}
                tone={
                  selectedVersion.state === "published"
                    ? "success"
                    : selectedVersion.state === "draft"
                      ? "warning"
                      : "neutral"
                }
                label={
                  selectedVersion.state === "seed"
                    ? "初始词库"
                    : `${statusLabels[selectedVersion.state]} V${selectedVersion.revision}`
                }
                expanded={showHistory}
                onClick={() => setShowHistory(true)}
              />
              {saved?.state === "draft" && (
                <DiscardGlossaryDraftButton
                  owner={owner}
                  draft={saved}
                  editing={!!copy?.dirty || busy}
                  effect={discardEffect(true, fallback)}
                  onDiscarded={() => afterDiscard(saved)}
                />
              )}
              {copy?.dirty && <StatusBadge tone="warning">未保存修改</StatusBadge>}
            </>
          }
          description="修改词条后先保存草稿，发布后供新校对任务使用。"
          status={
            <div className="flex flex-wrap items-center gap-2">
              {copy?.dirty ? (
                <p role="status" className="text-xs text-warning">
                  当前有未保存修改，保存后才会写入草稿版本。
                </p>
              ) : preview?.state === "retired" ? (
                <p className="text-xs text-secondary">当前为历史版本 V{preview.revision}。</p>
              ) : saved?.state === "draft" ? (
                <p role="status" className="text-xs text-secondary">
                  草稿 V{saved.revision} 已保存，发布前不影响已生效词库。
                </p>
              ) : (
                <p className="text-xs text-secondary">
                  {active.state === "published"
                    ? `当前编辑基线为已发布 V${active.revision}。`
                    : "当前为初始词库，保存后形成第一份草稿。"}
                </p>
              )}
              {preview?.state === "retired" && (
                <VersionRollbackButton
                  targetRevision={preview.revision}
                  effect="后续校对任务使用该版本，已冻结的任务保持原版本。"
                  disabled={busy || !active.id}
                  disabledReason={
                    busy ? "请等待当前操作完成" : !active.id ? "缺少发布基线" : undefined
                  }
                  onRollback={rollbackVersion}
                />
              )}
            </div>
          }
          actions={
            <>
              {copy?.dirty && (
                <Button
                  disabled={busy}
                  onClick={() =>
                    discardThen(() => {
                      setCopy(null);
                      setNotice("");
                    })
                  }
                >
                  放弃修改
                </Button>
              )}
              <Button
                ref={saveButton}
                disabled={!copy?.dirty || busy || stale}
                loading={saving.isPending}
                onClick={() => {
                  if (copy) saving.mutate(copy);
                }}
              >
                <Save aria-hidden />
                保存草稿
              </Button>
              <Button
                variant="primary"
                disabled={!saved || copy.dirty || busy || stale || !!preview}
                onClick={() => setConfirmPublish(true)}
              >
                <Check aria-hidden />
                发布词库
              </Button>
            </>
          }
        />
        {stale && (
          <p role="alert" className="mt-3 text-sm text-warning">
            已有更新的发布版本。可通过版本历史将草稿载入为新草稿后重新核对。
          </p>
        )}
        {notice && (
          <p role="status" className="mt-3 feedback-success">
            {notice}
          </p>
        )}
        {failure && (
          <p role="alert" className="mt-3 text-sm text-danger">
            {failure.message}
          </p>
        )}
        {current.isError && (
          <ReadFailure
            name="有效词库"
            stale
            retry={() => {
              void current.refetch();
            }}
          />
        )}
      </div>
      <div ref={termPanel} className="surface-panel overflow-clip">
        <PanelTitle
          icon={ListTree}
          title="词条列表"
          summary={
            <span className="text-xs text-secondary tabular-nums">
              {filtered.length} / {terms.length} 条
            </span>
          }
        />
        <div
          ref={measureToolbar}
          className="list-toolbar flex flex-wrap items-center gap-2 border-b border-border"
        >
          <div ref={selection} className="relative min-w-0 flex-1 sm:max-w-sm">
            <SearchInput
              label="搜索词条"
              placeholder="搜索标准词、关联词、错词"
              value={search}
              onChange={setSearch}
            />
          </div>
          <Button
            className="ml-auto"
            variant="primary"
            disabled={locked || terms.length >= 5000}
            ref={addTerm}
            onClick={(event) => {
              rememberTrigger(event.currentTarget);
              setEditing(emptyTerm);
            }}
          >
            <Plus aria-hidden />
            新增词条
          </Button>
        </div>
        {conflicts.size > 0 && (
          <p role="status" className="border-b border-border px-4 py-2 text-xs text-warning">
            存在 {conflicts.size} 个冲突错词，已标出。校对时不会自动采纳冲突映射。
          </p>
        )}
        {owner && global.isError && (
          <div className="px-4 py-2">
            <ReadFailure
              name="全局词库冲突检查"
              retry={() => {
                void global.refetch();
              }}
            />
          </div>
        )}
        <div className="[overflow-wrap:anywhere]">
          <table aria-label="词条列表" className="data-table w-full text-left @max-2xl:block">
            <thead className="column-heading bg-surface-muted text-xs font-medium text-secondary @max-2xl:sr-only">
              <tr>
                <th className="w-[23%] px-4 py-3">标准词</th>
                <th className="w-[28%] px-4 py-3">关联词、简称</th>
                <th className="px-4 py-3">核准错词</th>
                <th
                  className="w-24 px-2 py-3 text-right whitespace-nowrap"
                  title="本词库按标准词跨版本累计，每次已结算的真实校对请求计一次"
                >
                  调用次数
                </th>
                <th className="w-24 px-4 py-3 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border @max-2xl:block">
              {pagination.items.map((item, index) => (
                <tr
                  key={item.term}
                  className="interactive-row @max-2xl:grid @max-2xl:grid-cols-[minmax(0,1fr)_auto] @max-2xl:gap-y-2 @max-2xl:px-4 @max-2xl:py-3"
                >
                  <td className="px-4 py-3 font-medium break-all @max-2xl:self-center @max-2xl:p-0">
                    {item.term}
                  </td>
                  <td className="px-4 py-3 @max-2xl:col-span-2 @max-2xl:grid @max-2xl:grid-cols-[5rem_minmax(0,1fr)] @max-2xl:items-start @max-2xl:p-0">
                    <span className="text-xs leading-5 text-muted @2xl:hidden">关联词</span>
                    <TokenList values={item.cues} />
                  </td>
                  <td className="px-4 py-3 @max-2xl:col-span-2 @max-2xl:grid @max-2xl:grid-cols-[5rem_minmax(0,1fr)] @max-2xl:items-start @max-2xl:p-0">
                    <span className="text-xs leading-5 text-muted @2xl:hidden">核准错词</span>
                    <TokenList values={item.approved_aliases} conflicts={conflicts} />
                  </td>
                  <td className="px-2 py-3 text-right tabular-nums @max-2xl:col-span-2 @max-2xl:grid @max-2xl:grid-cols-[5rem_minmax(0,1fr)] @max-2xl:p-0 @max-2xl:text-left">
                    <span className="text-xs leading-5 text-muted @2xl:hidden">调用次数</span>
                    {counts.get(item.term) ?? "—"}
                  </td>
                  <td className="px-3 py-2 @max-2xl:col-start-2 @max-2xl:row-start-1 @max-2xl:p-0">
                    <div className="flex justify-end gap-0.5">
                      <Button
                        size="iconCompact"
                        variant="ghost"
                        aria-label={`编辑 ${item.term}`}
                        title="编辑词条"
                        disabled={locked}
                        data-edit-term={termOffset + index}
                        onClick={(event) => {
                          rememberTrigger(event.currentTarget, termOffset + index);
                          setEditing(item);
                        }}
                      >
                        <Pencil aria-hidden />
                      </Button>
                      <Button
                        size="iconCompact"
                        variant="ghost"
                        aria-label={`删除 ${item.term}`}
                        title="删除词条"
                        disabled={locked}
                        onClick={(event) => {
                          rememberTrigger(event.currentTarget, termOffset + index);
                          setRemoving(item);
                        }}
                      >
                        <Trash2 aria-hidden />
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!filtered.length && (
          <EmptyState
            title={terms.length ? "没有匹配的词条" : "还没有词条，点击新增词条开始维护。"}
            action={
              search ? (
                <Button size="compact" onClick={() => setSearch("")}>
                  清除筛选
                </Button>
              ) : null
            }
          />
        )}
        <Pagination sticky {...pagination.controls} />
      </div>
      {editing && (
        <TermDialog
          item={editing}
          terms={terms}
          onClose={() => setEditing(null)}
          onCloseAutoFocus={restoreTermFocus}
          onSave={(term) => {
            changeTerms(
              editing.term
                ? terms.map((item) => (item.term === editing.term ? term : item))
                : [...terms, term],
            );
            setEditing(null);
          }}
        />
      )}
      {removing && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open) setRemoving(null);
          }}
        >
          <DialogContent variant="confirm" onCloseAutoFocus={restoreTermFocus}>
            <DialogHeader>
              <DialogTitle icon={Trash2}>删除词条</DialogTitle>
            </DialogHeader>
            <DialogBody>
              <DialogDescription>
                从当前草稿中删除「{removing.term}」。发布后对后续校对生效。
              </DialogDescription>
            </DialogBody>
            <DialogFooter>
              <DialogClose asChild>
                <Button>取消</Button>
              </DialogClose>
              <Button
                variant="danger"
                onClick={() => {
                  changeTerms(terms.filter((item) => item.term !== removing.term));
                  setRemoving(null);
                }}
              >
                删除
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
      <Dialog
        open={showHistory}
        onOpenChange={(open) => {
          if (!loadingVersion.isPending) setShowHistory(open);
        }}
      >
        <VersionHistorySheet
          description={`${owner ? "博主专用词库" : "全局词库"} · 点击版本切换查看，历史版本可回滚为新发布版本。`}
          archived={archivedHistory}
          onArchivedChange={setArchivedHistory}
          rows={historyPagination.items}
          pagination={historyPagination.controls}
          triggerRef={historyTrigger}
          query={history}
          discarded={discarded}
          busy={busy}
          afterList={
            loadingVersion.error && (
              <p role="alert" className="mt-2 text-sm text-danger">
                {loadingVersion.error.message}
              </p>
            )
          }
        >
          {(version) => {
            if (archivedHistory) return <DiscardedGlossaryVersion version={version} />;
            const resume = version.state === "draft" && version.base_version_id === active.id;
            const selected = !!version.id && version.id === selectedId;
            return (
              <div className="flex items-start gap-1">
                <button
                  type="button"
                  aria-pressed={selected}
                  aria-label={`${statusLabels[version.state]} V${version.revision}`}
                  disabled={!version.id || busy}
                  onClick={() =>
                    discardThen(() => {
                      if (version.id) loadingVersion.mutate(version.id);
                    })
                  }
                  className="min-w-0 flex-1 rounded-md border border-transparent p-2 text-left hover:bg-surface-muted aria-pressed:border-accent/30 aria-pressed:bg-accent/5 disabled:pointer-events-none disabled:opacity-50"
                >
                  <span className="flex flex-wrap items-center gap-1.5">
                    <StatusBadge
                      tone={
                        version.state === "published"
                          ? "success"
                          : version.state === "draft"
                            ? "warning"
                            : "neutral"
                      }
                    >
                      {statusLabels[version.state]} V{version.revision}
                    </StatusBadge>
                    {selected && <Check className="ml-auto size-4 text-accent" />}
                  </span>
                  <span className="mt-1 block text-sm wrap-anywhere text-ink">
                    {resume
                      ? "打开草稿继续编辑"
                      : version.state === "retired"
                        ? "查看历史版本"
                        : version.state === "draft"
                          ? "查看已保存草稿"
                          : "当前发布版"}
                  </span>
                  {version.created_at && (
                    <time
                      dateTime={version.created_at}
                      className="mt-1 block text-xs text-secondary tabular-nums"
                    >
                      {formatBeijingTime(version.created_at)}
                    </time>
                  )}
                </button>
                {version.state === "draft" && (
                  <DiscardGlossaryDraftButton
                    inHistory
                    owner={owner}
                    draft={version}
                    editing={!!copy?.dirty || busy}
                    effect={discardEffect(selected, fallback)}
                    onDiscarded={() => afterDiscard(version)}
                  />
                )}
              </div>
            );
          }}
        </VersionHistorySheet>
      </Dialog>
      <Dialog
        open={!!confirmDiscard}
        onOpenChange={(open) => {
          if (!open) setConfirmDiscard(null);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={TriangleAlert}>放弃修改？</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>当前词条的未保存修改将丢失。</DialogDescription>
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button>继续编辑</Button>
            </DialogClose>
            <Button
              variant="danger"
              onClick={() => {
                confirmDiscard?.();
                setConfirmDiscard(null);
              }}
            >
              放弃修改
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog
        open={confirmPublish}
        onOpenChange={(open) => {
          if (!publishing.isPending) setConfirmPublish(open);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={Send}>发布词库 V{saved?.revision}</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              发布 {terms.length} 条词条，后续校对任务使用此版本，已冻结的任务保持原版本。
            </DialogDescription>
            {publishing.error && (
              <p role="alert" className="mt-3 text-sm text-danger">
                {publishing.error.message}
              </p>
            )}
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button disabled={publishing.isPending}>取消</Button>
            </DialogClose>
            <Button
              variant="primary"
              loading={publishing.isPending}
              disabled={!saved || stale}
              onClick={() => {
                if (saved) publishing.mutate(saved);
              }}
            >
              确认发布
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}

export function GlossaryPage() {
  const { creatorId } = useParams();
  const location = useLocation();
  const [owner, setOwner] = useTabState<string | null>("glossary-owner", creatorId ?? null);
  const seen = useRef(location.key);
  useEffect(() => {
    if (location.key === seen.current) return;
    seen.current = location.key;
    setOwner(creatorId ?? null);
  }, [creatorId, location.key, setOwner]);
  return (
    <div className="@container space-y-5">
      <PageHeader description="维护通用词和博主专用词。保存草稿后，发布才会用于新的校对任务。" />
      <div className="grid grid-cols-1 items-start gap-3 lg:grid-cols-[252px_minmax(0,1fr)]">
        <GlossaryScope owner={owner} onSelect={setOwner} />
        <GlossaryEditor key={owner ?? "global"} owner={owner} />
      </div>
    </div>
  );
}
