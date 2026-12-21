import { PanelHeading, PanelTitle } from "../components/PanelHeader";
import { measureToolbar } from "../lib/stickyOffset";
import { Pagination } from "../components/Pagination";
import { useCursorPagination, usePagination } from "../lib/usePagination";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  TriangleAlert,
  Send,
  BookOpenText,
  ListTree,
  History,
  Pencil,
  Plus,
  Search,
  Trash2,
  Save,
  Check,
} from "lucide-react";
import { useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { listCreators } from "../api/creators";
import {
  listGlossaryVersions,
  publishGlossary,
  readGlossary,
  readGlossaryVersion,
  saveGlossary,
  type Glossary,
  type GlossaryTerm,
  type GlossaryVersion,
} from "../api/glossary";
import { PageHeader } from "../components/PageHeader";
import { ReadFailure } from "../components/ReadFailure";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Select } from "../components/ui/select";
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

const versionsKey = (owner: string | null) => ["glossary", owner, "versions"] as const;
const currentKey = (owner: string | null) => ["glossary", owner, "current"] as const;
const statusLabels = { seed: "初始词库", draft: "草稿", published: "已发布", retired: "历史版本" };
const emptyTerm: GlossaryTerm = { term: "", cues: [], approved_aliases: [] };
const pageSize = 50;

type WorkingCopy = {
  base: string | null;
  terms: GlossaryTerm[];
  saved: GlossaryVersion | null;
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
  onSave,
}: {
  item: GlossaryTerm;
  terms: GlossaryTerm[];
  onClose: () => void;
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
      <DialogContent variant="form">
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

function GlossaryEditor({ owner }: { owner: string | null }) {
  const { csrfToken } = useSession();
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
  const [copy, setCopy] = useTabState<WorkingCopy | null>("glossary-copy", null);
  const [search, setSearch] = useTabState("glossary-search", "");
  const [editing, setEditing] = useState<GlossaryTerm | null>(null);
  const [removing, setRemoving] = useState<GlossaryTerm | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const [confirmPublish, setConfirmPublish] = useState(false);
  const [confirmDiscard, setConfirmDiscard] = useState<(() => void) | null>(null);
  const [publishKey, setPublishKey] = useState(newIdempotencyKey);
  const [notice, setNotice] = useState("");
  const active = current.data;
  const terms = copy?.terms ?? active?.terms ?? [];
  const work = copy ? copy.base : (active?.id ?? null);
  const stale = copy !== null && copy.base !== (active?.id ?? null);
  const saved = copy?.saved;
  const saving = useMutation({
    mutationFn: (working: WorkingCopy) =>
      saveGlossary(
        { creator_id: owner, base_version_id: working.base, terms: working.terms },
        csrfToken,
        working.key,
      ),
    onSuccess: (version) => {
      setCopy({
        base: version.base_version_id,
        terms: version.terms,
        saved: version,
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
      await client.invalidateQueries({ queryKey: ["glossary", owner] });
      setCopy(null);
      setConfirmPublish(false);
      setNotice("词库已发布");
      setPublishKey(newIdempotencyKey());
    },
  });
  const loadingVersion = useMutation({
    mutationFn: (id: string) => readGlossaryVersion(id),
    onSuccess: (version: Glossary) => {
      const resume = version.state === "draft" && version.base_version_id === (active?.id ?? null);
      setCopy({
        base: active?.id ?? null,
        terms: version.terms,
        saved: resume ? version : null,
        dirty: !resume,
        key: newIdempotencyKey(),
      });
      setShowHistory(false);
      setSearch("");
      setNotice(
        resume
          ? `已打开草稿 V${version.revision}`
          : `已载入 V${version.revision}，保存后可重新发布`,
      );
    },
  });
  const busy = saving.isPending || publishing.isPending || loadingVersion.isPending;
  const conflicts = conflictAliases(owner ? [...(global.data?.terms ?? []), ...terms] : terms);
  const normalized = search.trim().toLocaleLowerCase();
  const filtered = terms.filter((term) =>
    [term.term, ...term.cues, ...term.approved_aliases].some((value) =>
      value.toLocaleLowerCase().includes(normalized),
    ),
  );
  const pagination = usePagination(
    filtered,
    "glossary.terms.page",
    JSON.stringify([owner, search, work]),
    pageSize,
  );
  const historyPagination = usePagination(
    history.data?.items ?? [],
    "glossary.history.page",
    owner ?? "global",
    10,
  );
  const changeTerms = (next: GlossaryTerm[]) => {
    setCopy({ base: work, terms: next, saved: null, dirty: true, key: newIdempotencyKey() });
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
        name="财经词库"
        retry={() => {
          void current.refetch();
        }}
        retrying={current.isFetching}
        message={current.error.message}
      />
    );
  return (
    <section className="space-y-3">
      <div className="surface-panel p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <PanelHeading icon={BookOpenText}>{owner ? "博主专用词库" : "全局词库"}</PanelHeading>
              <StatusBadge tone={active.state === "published" ? "success" : "neutral"}>
                {active.state === "published" ? `已发布 V${active.revision}` : "初始词库"}
              </StatusBadge>
              {copy && (
                <StatusBadge tone="warning">
                  {copy.dirty ? "未保存草稿" : `草稿 V${saved?.revision ?? ""}`}
                </StatusBadge>
              )}
            </div>
            <p className="text-xs text-secondary">
              {owner
                ? "仅用于此博主的逐字稿校对，与全局词库共同召回。"
                : "适用于所有博主的逐字稿校对。"}{" "}
              已生效 {active.terms.length} 条。
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => setShowHistory(true)} disabled={busy}>
              <History aria-hidden />
              版本历史
            </Button>
            {copy && (
              <Button
                disabled={busy}
                onClick={() =>
                  discardThen(() => {
                    setCopy(null);
                    setNotice("");
                  })
                }
              >
                返回已发布词库
              </Button>
            )}
            <Button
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
              disabled={!saved || copy.dirty || busy || stale}
              onClick={() => setConfirmPublish(true)}
            >
              <Check aria-hidden />
              发布词库
            </Button>
          </div>
        </div>
        {stale && (
          <p role="alert" className="mt-3 text-sm text-warning">
            已有更新的发布版本。可通过版本历史将草稿载入为新草稿后重新核对。
          </p>
        )}
        {notice && (
          <p role="status" className="mt-3 text-sm text-success">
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
      <div className="surface-panel overflow-clip">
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
          className="list-toolbar flex flex-wrap items-center gap-2 border-b border-border p-3 sm:p-4"
        >
          <div className="relative min-w-0 flex-1 sm:max-w-sm">
            <Search
              aria-hidden
              className="pointer-events-none absolute top-2.5 left-3 size-4 text-muted"
            />
            <Input
              className="pl-9"
              aria-label="搜索词条"
              placeholder="搜索标准词、关联词、错词"
              value={search}
              onChange={(event) => {
                setSearch(event.target.value);
              }}
            />
          </div>
          <Button
            className="ml-auto"
            variant="primary"
            disabled={busy || terms.length >= 5000}
            onClick={() => setEditing(emptyTerm)}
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
          <table aria-label="词条列表" className="w-full text-left text-sm @max-2xl:block">
            <thead className="column-heading bg-surface-muted text-xs font-medium text-secondary @max-2xl:sr-only">
              <tr>
                <th className="w-[23%] px-4 py-3">标准词</th>
                <th className="w-[35%] px-4 py-3">关联词、简称</th>
                <th className="px-4 py-3">核准错词</th>
                <th className="w-24 px-4 py-3 text-right">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border @max-2xl:block">
              {pagination.items.map((item) => (
                <tr
                  key={item.term}
                  className="hover:bg-surface-muted/50 @max-2xl:grid @max-2xl:grid-cols-[minmax(0,1fr)_auto] @max-2xl:gap-y-2 @max-2xl:px-4 @max-2xl:py-3"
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
                  <td className="px-3 py-2 @max-2xl:col-start-2 @max-2xl:row-start-1 @max-2xl:p-0">
                    <div className="flex justify-end gap-0.5">
                      <Button
                        size="iconCompact"
                        variant="ghost"
                        aria-label={`编辑 ${item.term}`}
                        title="编辑词条"
                        disabled={busy}
                        onClick={() => setEditing(item)}
                      >
                        <Pencil aria-hidden />
                      </Button>
                      <Button
                        size="iconCompact"
                        variant="ghost"
                        aria-label={`删除 ${item.term}`}
                        title="删除词条"
                        disabled={busy}
                        onClick={() => setRemoving(item)}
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
          <div className="flex flex-col items-center gap-2 px-4 py-12 text-sm text-secondary">
            <BookOpenText aria-hidden className="size-6 text-muted" />
            {terms.length ? "没有匹配的词条" : "还没有词条，点击新增词条开始维护。"}
          </div>
        )}
        <Pagination sticky {...pagination.controls} />
      </div>
      {editing && (
        <TermDialog
          item={editing}
          terms={terms}
          onClose={() => setEditing(null)}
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
          <DialogContent variant="confirm">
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
        <DialogContent>
          <DialogHeader>
            <DialogTitle icon={History}>词库版本历史</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>
              打开草稿继续编辑，历史版本可载入为新草稿并重新发布。
            </DialogDescription>
            <div className="mt-4 divide-y divide-border">
              {history.isPending && <InlineLoading label="正在读取历史" />}
              {history.isError && (
                <ReadFailure
                  name="词库版本"
                  retry={() => {
                    void history.refetch();
                  }}
                />
              )}
              {history.data?.items.length === 0 && (
                <p className="py-5 text-sm text-secondary">暂无保存版本。</p>
              )}
              {historyPagination.items.map((version) => (
                <div key={version.id} className="flex flex-wrap items-center gap-2 py-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2 text-sm font-medium">
                      V{version.revision}
                      <StatusBadge
                        tone={
                          version.state === "published"
                            ? "success"
                            : version.state === "draft"
                              ? "warning"
                              : "neutral"
                        }
                      >
                        {statusLabels[version.state]}
                      </StatusBadge>
                    </div>
                    <p className="mt-1 text-xs text-muted">
                      {version.created_at ? formatBeijingTime(version.created_at) : ""}
                    </p>
                  </div>
                  <Button
                    size="compact"
                    disabled={!version.id || busy}
                    onClick={() =>
                      discardThen(() => {
                        if (version.id) loadingVersion.mutate(version.id);
                      })
                    }
                  >
                    {version.state === "draft" && version.base_version_id === active.id
                      ? "打开草稿"
                      : "载入为新草稿"}
                  </Button>
                </div>
              ))}
            </div>
            {loadingVersion.error && (
              <p role="alert" className="mt-2 text-sm text-danger">
                {loadingVersion.error.message}
              </p>
            )}
          </DialogBody>
          <DialogFooter className="block border-t-0 p-0">
            <Pagination {...historyPagination.controls} />
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog
        open={!!confirmDiscard}
        onOpenChange={(open) => {
          if (!open) setConfirmDiscard(null);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={TriangleAlert}>放弃未保存的编辑？</DialogTitle>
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
              放弃编辑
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
  const owner = creatorId ?? null;
  const navigate = useNavigate();
  const creators = useInfiniteQuery({
    queryKey: ["glossary", "creators"],
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) => listCreators(pageParam, signal, undefined, 25),
    getNextPageParam: (page) => page.next_cursor,
  });
  const pagination = useCursorPagination("glossary.creators.page", "", creators);
  const options = creators.data?.pages[pagination.page]?.items ?? [];
  const selected = creators.data?.pages
    .flatMap((page) => page.items)
    .find((item) => item.id === owner);
  return (
    <div className="@container space-y-4">
      <PageHeader description="维护财经术语、博主专用词和自动校对错词映射。" />
      <div className="flex flex-wrap items-center gap-3">
        <label htmlFor="glossary-scope" className="text-sm font-medium">
          词库范围
        </label>
        <Select
          id="glossary-scope"
          className="max-w-[min(22rem,70vw)]"
          value={owner ?? ""}
          onChange={(event) => {
            void navigate(event.target.value ? `/glossary/${event.target.value}` : "/glossary");
          }}
        >
          <option value="">全局词库</option>
          {owner && !options.some((item) => item.id === owner) && (
            <option value={owner}>{selected ? `${selected.name} · 专用词库` : "当前博主"}</option>
          )}
          {options.map((creator) => (
            <option key={creator.id} value={creator.id}>
              {creator.name} · 专用词库
            </option>
          ))}
        </Select>
        <Pagination {...pagination.controls} />
        {creators.isPending && <InlineLoading label="正在读取博主" />}
        {creators.isError && !creators.isFetchNextPageError && (
          <ReadFailure
            name="博主列表"
            retry={() => {
              void creators.refetch();
            }}
          />
        )}
      </div>
      <GlossaryEditor key={owner ?? "global"} owner={owner} />
    </div>
  );
}
