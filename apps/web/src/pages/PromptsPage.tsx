import { ContentTab, ContentTabs } from "../components/ui/content-tabs";
import { PanelLoading } from "../components/Loading";
import { PanelHeading } from "../components/PanelHeader";
import { measureToolbar } from "../lib/stickyOffset";
import { PromptPreviewPanel } from "./PromptPreviewPanel";
import { PromptDiff } from "./PromptDiff";
import { Select } from "../components/ui/select";
import { Pagination } from "../components/Pagination";
import { useCursorPagination } from "../lib/usePagination";
import {
  useInfiniteQuery,
  useIsMutating,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  TriangleAlert,
  Braces,
  FolderTree,
  ChevronDown,
  ChevronRight,
  CircleHelp,
  Maximize2,
  Minimize2,
  Check,
  X,
  FileText,
  FileMinus2,
  FilePlus2,
  History,
  Save,
  Search,
  TestTube,
  GitCompareArrows,
  FlaskConical,
  ListChecks,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import {
  listPrompts,
  listPromptVersions,
  readPromptVersion,
  savePromptDraft,
  type PromptTemplate,
  type PromptVersion,
} from "../api/prompts";
import { PromptReviewPanel, PromptRunsPanel } from "./PromptReviewPanel";
import { CopyValue } from "../components/CopyValue";
import { PromptTextEditor } from "./PromptTextEditor";
import { DetailPageHeader } from "../components/DetailPageHeader";
import { PageHeader } from "../components/PageHeader";
import { ReadFailure } from "../components/ReadFailure";
import { Badge, StatusBadge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogTrigger,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
} from "../components/ui/dialog";
import { Input } from "../components/ui/input";
import { InlineLoading } from "../components/ui/skeleton";
import { cn, formatBeijingTime, newIdempotencyKey } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { useTabState } from "../stores/tabState";

const integrations = {
  pilot: "受控试用",
  offline: "离线接入",
  shared: "公共规则",
  planned: "规划模板",
} as const;
const groups: PromptTemplate["integration"][] = ["pilot", "offline", "shared", "planned"];
const labels = { draft: "草稿", published: "已发布", retired: "历史版本" } as const;
const releaseNotice =
  "草稿通过历史样本评测并经人工确认后方可发布。真实模型测试受授权和预算限制，回滚保留历史版本。";
const panel = "rounded-lg border border-border bg-surface";
const templateKey = ["prompts"] as const;
const historyKey = (id: string) => ["prompts", id, "versions"] as const;

type Copy = {
  templateId: string;
  baseId: string;
  body: string;
  reason: string;
  key: string;
};
type View = "editor" | "compare" | "preview" | "review" | "runs";

function VersionBadge({ version }: { version: PromptVersion }) {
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
      {labels[version.state]} V{version.revision}
    </StatusBadge>
  );
}

function VersionSummary({
  version,
  body,
  reason,
}: {
  version: PromptVersion;
  body: string;
  reason?: string | undefined;
}) {
  const note = reason === undefined ? version.change_reason : reason.trim();
  return (
    <div className="space-y-1 text-xs text-secondary">
      <div className="flex flex-wrap gap-x-2 gap-y-1 tabular-nums">
        {reason === undefined ? (
          <time dateTime={version.created_at}>{formatBeijingTime(version.created_at)}</time>
        ) : (
          <span>基于 V{version.revision} 编辑</span>
        )}
        <span>{body.length.toLocaleString("zh-CN")} 字符</span>
      </div>
      {note &&
        (note.length > 48 ? (
          <details className="break-words text-ink">
            <summary className="cursor-pointer text-accent">修改说明</summary>
            {note}
          </details>
        ) : (
          <p className="break-words text-ink">{note}</p>
        ))}
    </div>
  );
}

function PromptEditor({
  templates,
  template,
  copy,
  setCopy,
  selectedVersion,
  setSelectedVersion,
  askDiscard,
  focused,
}: {
  templates: PromptTemplate[];
  template: PromptTemplate;
  copy: Copy | null;
  setCopy: (value: Copy | null) => void;
  selectedVersion: string | null;
  setSelectedVersion: (value: string | null) => void;
  focused: boolean;
  askDiscard: (action: () => void) => void;
}) {
  const { csrfToken } = useSession();
  const client = useQueryClient();
  const [sample, setSample] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const reasonInput = useRef<HTMLInputElement>(null);
  const editorSection = useRef<HTMLElement>(null);
  function revealEditorStart() {
    const editor = editorSection.current;
    const bar = editor?.firstElementChild;
    if (bar && bar.getBoundingClientRect().top > editor.getBoundingClientRect().top + 1) {
      editor.scrollIntoView({ block: "start" });
    }
  }
  const [view, setView] = useState<View>("editor");
  const versions = useInfiniteQuery({
    queryKey: historyKey(template.id),
    queryFn: ({ pageParam, signal }) => listPromptVersions(template.id, pageParam, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const pagination = useCursorPagination("prompt.versions.page", template.id, versions, 10);
  const rows = versions.data?.pages[pagination.page]?.items ?? [];
  const latest = versions.data?.pages[0]?.items[0];
  const activeId = selectedVersion ?? template.published_version_id ?? latest?.id;
  const selected = useQuery({
    queryKey: ["prompt-version", activeId],
    queryFn: ({ signal }) => {
      if (!activeId) throw new Error("未选择提示词版本");
      return readPromptVersion(activeId, signal);
    },
    enabled: !!activeId,
  });
  const version = selected.data;
  const working = copy?.templateId === template.id ? copy : null;
  const [baseChoice, setBaseChoice] = useState<string | null>(null);
  const history = versions.data?.pages.flatMap((page) => page.items) ?? [];
  const publishedId = template.published_version_id;
  const previous = history.find((row) => version && row.revision < version.revision);
  const defaultBase =
    !working && activeId === publishedId
      ? (previous?.id ?? publishedId)
      : (publishedId ?? (working ? activeId : previous?.id));
  const baseId =
    history.some((row) => row.id === baseChoice) || (baseChoice && baseChoice === publishedId)
      ? baseChoice
      : defaultBase;
  const baseline = useQuery({
    queryKey: ["prompt-version", baseId],
    queryFn: ({ signal }) => {
      if (!baseId) throw new Error("尚无对比基准");
      return readPromptVersion(baseId, signal);
    },
    enabled: view === "compare" && !!baseId,
  });
  const edited = working?.body ?? version?.body ?? "";
  const stale = !!working && !!latest && working.baseId !== latest.id;
  const save = useMutation({
    mutationKey: ["prompt-draft-save"],
    mutationFn: (draft: Copy) => {
      if (!version) throw new Error("未选择提示词版本");
      return savePromptDraft(
        template.id,
        {
          body: draft.body,
          change_reason: draft.reason,
          base_version_id: draft.baseId,
          model_role: version.model_role,
          schema_ref: version.schema_ref,
        },
        csrfToken,
        draft.key,
      );
    },
    onSuccess: async (result) => {
      client.setQueryData(["prompt-version", result.id], result);
      setCopy(null);
      setSelectedVersion(result.id);
      await Promise.all([
        client.invalidateQueries({ queryKey: historyKey(template.id) }),
        client.invalidateQueries({ queryKey: templateKey, exact: true }),
      ]);
    },
  });
  function chooseVersion(id: string, keepBase: string | null = null) {
    if (save.isPending) return;
    if (id === version?.id) {
      setHistoryOpen(false);
      return;
    }
    askDiscard(() => {
      setCopy(null);
      setSelectedVersion(id);
      setSample(null);
      setHistoryOpen(false);
      setBaseChoice(keepBase);
      save.reset();
    });
  }

  function edit(body: string, reason: string) {
    if (!version || !latest || save.isPending) return;
    save.reset();
    if (body === version.body && !reason) {
      setCopy(null);
      return;
    }
    setCopy({
      templateId: template.id,
      baseId: working?.baseId ?? latest.id,
      body,
      reason,
      key: newIdempotencyKey(),
    });
  }

  if (versions.isPending || (activeId && selected.isPending)) {
    return <PanelLoading label="读取提示词版本" />;
  }
  if ((versions.isError && !versions.data) || selected.isError) {
    return (
      <div className={cn(panel, "p-5")}>
        <ReadFailure
          name="提示词版本"
          retry={() => {
            void versions.refetch();
            void selected.refetch();
          }}
        />
      </div>
    );
  }
  if (!version || !latest) {
    return (
      <div className={cn(panel, "p-5 text-sm text-secondary")}>
        尚无已导入的版本，请检查模板初始化状态。
      </div>
    );
  }
  const canSave =
    !!working &&
    !stale &&
    !save.isPending &&
    !!working.body.trim() &&
    !!working.reason.trim() &&
    working.body !== version.body;
  const saveButton = (
    <Button
      variant="primary"
      loading={save.isPending}
      disabled={!canSave}
      aria-keyshortcuts="Control+s Meta+s"
      title="保存草稿（Ctrl / ⌘ + S）"
      onClick={() => working && save.mutate(working)}
    >
      <Save /> 保存草稿
    </Button>
  );
  const feedback = (
    <>
      {stale && (
        <p role="alert" className="px-4 pt-3 text-sm text-warning">
          版本基线已更新，请复制修改内容并重新选择最新版本。
        </p>
      )}
      {save.isError && (
        <p role="alert" className="px-4 pt-3 text-sm text-danger">
          {save.error.message}
        </p>
      )}
      {view === "editor" && save.isSuccess && !working && (
        <p role="status" className="px-4 pt-3 text-sm text-success">
          草稿已保存，等待样本评测。
        </p>
      )}
    </>
  );
  const versionOptions = view === "compare" && (
    <>
      {publishedId && !history.some((row) => row.id === publishedId) && (
        <option value={publishedId}>
          已发布{" "}
          {version.id === publishedId
            ? `V${version.revision}`
            : baseline.data?.id === publishedId && `V${baseline.data.revision}`}
        </option>
      )}
      {history.map((row) => (
        <option key={row.id} value={row.id}>
          {labels[row.state]} V{row.revision}
        </option>
      ))}
    </>
  );
  const versionHistory = (
    <section
      className={cn(
        "p-3 [&>nav]:px-0 [&>nav]:pb-0",
        historyOpen ? "border-b border-border bg-surface-muted/30" : panel,
      )}
    >
      <h3 className="mb-2 flex items-center gap-2 px-1 text-sm font-semibold">
        <History className="size-4 text-accent" /> 版本历史
      </h3>
      <ol
        aria-label="版本历史"
        key={pagination.page}
        className="max-h-80 overflow-y-auto overscroll-contain"
      >
        {rows.map((row) => (
          <li
            key={row.id}
            className="relative pl-5 pb-1 last:pb-0 before:absolute before:inset-y-0 before:left-2 before:w-px before:bg-border first:before:top-5 last:before:bottom-auto last:before:h-5 only:before:hidden"
          >
            <span
              aria-hidden="true"
              className={cn(
                "absolute left-1 top-4 size-2 rounded-full ring-2 ring-surface",
                row.state === "published"
                  ? "bg-success"
                  : row.state === "draft"
                    ? "bg-warning"
                    : "bg-muted",
              )}
            />
            <button
              type="button"
              aria-pressed={row.id === version.id}
              onClick={() => chooseVersion(row.id)}
              className="block w-full rounded-md border border-transparent p-2 text-left hover:bg-surface-muted aria-pressed:border-accent/30 aria-pressed:bg-accent/5"
            >
              <span className="flex flex-wrap items-center gap-1.5">
                <VersionBadge version={row} />
                {row.id === latest.id && row.state === "draft" && (
                  <span className="text-xs text-secondary">最新</span>
                )}
                {version.id === row.id && <Check className="ml-auto size-4 text-accent" />}
              </span>
              {row.change_reason && (
                <span
                  title={row.change_reason}
                  className={cn(
                    "mt-1 block break-words text-sm text-ink",
                    row.id !== version.id && "line-clamp-2",
                  )}
                >
                  {row.change_reason}
                </span>
              )}
              <time
                dateTime={row.created_at}
                className="mt-1 block text-xs tabular-nums text-secondary"
              >
                {formatBeijingTime(row.created_at)}
              </time>
            </button>
          </li>
        ))}
      </ol>
      <Pagination {...pagination.controls} />
    </section>
  );
  return (
    <div
      className={cn(
        "grid min-w-0 items-start gap-3",
        !focused && "xl:grid-cols-[minmax(0,1fr)_260px]",
      )}
    >
      <section ref={editorSection} className={cn(panel, "min-w-0 @container")}>
        <div ref={measureToolbar} className="prompt-toolbar rounded-t-[inherit] bg-surface">
          <div
            className={cn(
              "flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-3",
              view === "compare" && "@max-md:flex-nowrap @max-md:px-3 @max-md:py-2",
            )}
          >
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <PanelHeading icon={FileText} title={template.key} className="min-w-0 text-ink">
                  {template.name}
                </PanelHeading>
                <button
                  type="button"
                  className="flex min-h-8 items-center gap-1 rounded-md px-1 text-secondary hover:bg-surface-muted"
                  aria-label={`切换版本，当前为${labels[version.state]} V${version.revision}`}
                  title="切换版本"
                  aria-expanded={historyOpen}
                  onClick={() => {
                    revealEditorStart();
                    setHistoryOpen(!historyOpen);
                  }}
                >
                  <VersionBadge version={version} />
                  <ChevronDown className={cn("size-3.5", historyOpen && "rotate-180")} />
                </button>
                {working && (
                  <Badge className={cn("text-warning", view === "compare" && "@max-md:hidden")}>
                    未保存修改
                  </Badge>
                )}
              </div>
              <p className={cn("text-xs text-secondary", view === "compare" && "@max-md:hidden")}>
                {integrations[template.integration]}
              </p>
            </div>
            {view !== "editor" && working && saveButton}
          </div>
          <ContentTabs
            className="grid grid-cols-5 border-b border-border p-1.5 @xl:flex @xl:p-2"
            aria-label="编辑区域"
          >
            {(
              [
                { key: "editor", label: "提示词正文", short: "正文", icon: FileText },
                { key: "compare", label: "版本对比", short: "对比", icon: GitCompareArrows },
                { key: "preview", label: "编译预览", short: "预览", icon: TestTube },
                { key: "review", label: "评测与发布", short: "评测", icon: FlaskConical },
                { key: "runs", label: "执行日志", short: "日志", icon: ListChecks },
              ] as const
            ).map(({ key, label, short, icon: Icon }) => (
              <ContentTab
                key={key}
                aria-label={label}
                title={label}
                className="min-w-0 gap-1 px-0 @xl:gap-1.5 @xl:px-2"
                active={view === key}
                onClick={() => {
                  if (key !== view) revealEditorStart();
                  setView(key);
                }}
              >
                <Icon aria-hidden className="hidden @sm:block" />
                <span className="@xl:hidden">{short}</span>
                <span className="hidden @xl:inline">{label}</span>
              </ContentTab>
            ))}
          </ContentTabs>
        </div>
        {historyOpen && versionHistory}
        {view !== "editor" && feedback}
        {view === "editor" && (
          <div
            className="space-y-2 px-4 pt-2 pb-4"
            onKeyDown={(event) => {
              if (
                !(event.ctrlKey || event.metaKey) ||
                event.key.toLowerCase() !== "s" ||
                event.altKey ||
                event.shiftKey ||
                event.nativeEvent.isComposing
              )
                return;
              event.preventDefault();
              if (event.repeat) return;
              if (canSave) save.mutate(working);
              else if (working && !working.reason.trim()) reasonInput.current?.focus();
            }}
          >
            <PromptTextEditor
              title={template.name}
              value={edited}
              focused={focused}
              disabled={save.isPending}
              onChange={(text) => edit(text, working?.reason ?? "")}
              feedback={feedback}
            >
              <div className="prompt-save flex flex-wrap items-end gap-2 bg-surface">
                <label className="min-w-0 flex-[1_1_11rem] space-y-1.5 text-sm">
                  <span className="font-medium text-ink">修改说明</span>
                  <Input
                    ref={reasonInput}
                    aria-label="修改说明"
                    maxLength={500}
                    value={working?.reason ?? ""}
                    disabled={save.isPending}
                    onChange={(event) => edit(edited, event.target.value)}
                    placeholder="保存草稿前，请填写本次调整的目标"
                  />
                </label>
                {working && (
                  <Button
                    size="compact"
                    variant="ghost"
                    onClick={() => askDiscard(() => setCopy(null))}
                  >
                    放弃修改
                  </Button>
                )}
                {saveButton}
              </div>
            </PromptTextEditor>
          </div>
        )}
        {view === "compare" && (
          <div className="space-y-3 p-3">
            <div className="grid min-w-0 grid-cols-1 gap-2 @min-[280px]:grid-cols-2">
              <div className="min-w-0 space-y-1 rounded-md border border-border p-1.5 @md:space-y-2 @md:p-2.5">
                <div className="flex items-center justify-between gap-1 text-xs font-medium">
                  <span className="flex items-center gap-2">
                    <FileMinus2 aria-hidden className="size-4 shrink-0 text-danger" />
                    对比基准
                  </span>
                  {baseline.data && (
                    <CopyValue compact label="基准正文" value={baseline.data.body} />
                  )}
                </div>
                <div className="grid grid-cols-1">
                  <Select
                    aria-label="对比基准"
                    value={baseId ?? ""}
                    className="h-8 w-full min-w-0 @max-md:pl-1.5 @max-md:text-xs"
                    onChange={(event) => setBaseChoice(event.target.value)}
                  >
                    {!baseId && <option value="">选择对比基准</option>}
                    {versionOptions}
                  </Select>
                </div>
                {baseId && baseline.data && (
                  <VersionSummary version={baseline.data} body={baseline.data.body} />
                )}
              </div>
              <div className="min-w-0 space-y-1 rounded-md border border-border p-1.5 @md:space-y-2 @md:p-2.5">
                <div className="flex items-center justify-between gap-1 text-xs font-medium">
                  <span className="flex items-center gap-2">
                    <FilePlus2 aria-hidden className="size-4 shrink-0 text-success" />
                    当前版本
                  </span>
                  <CopyValue compact label="当前正文" value={edited} />
                </div>
                {working ? (
                  <div className="flex h-8 items-center">
                    <Badge className="text-warning">未保存草稿</Badge>
                  </div>
                ) : (
                  <div className="grid grid-cols-1">
                    <Select
                      aria-label="当前对比版本"
                      value={version.id}
                      disabled={save.isPending}
                      className="h-8 w-full min-w-0 @max-md:pl-1.5 @max-md:text-xs"
                      onChange={(event) => chooseVersion(event.target.value, baseId ?? null)}
                    >
                      {versionOptions}
                    </Select>
                  </div>
                )}
                <VersionSummary version={version} body={edited} reason={working?.reason} />
              </div>
            </div>
            {(versions.hasNextPage ||
              (baseId !== publishedId && publishedId) ||
              (working && baseId !== version.id)) && (
              <div className="flex flex-wrap gap-1">
                {publishedId && baseId !== publishedId && (
                  <Button size="compact" variant="ghost" onClick={() => setBaseChoice(publishedId)}>
                    与发布版对比
                  </Button>
                )}
                {working && baseId !== version.id && (
                  <Button size="compact" variant="ghost" onClick={() => setBaseChoice(version.id)}>
                    与编辑前对比
                  </Button>
                )}
                {versions.hasNextPage && (
                  <Button
                    size="compact"
                    variant="ghost"
                    loading={versions.isFetchingNextPage}
                    disabled={versions.isFetching}
                    onClick={() => void versions.fetchNextPage()}
                  >
                    {versions.isFetchNextPageError ? "加载失败，点击重试" : "加载更早版本"}
                  </Button>
                )}
              </div>
            )}
            {!baseId ? (
              <p className="text-sm text-secondary">尚无发布版本，请选择对比基准。</p>
            ) : baseline.isError ? (
              <ReadFailure name="对比基准" retry={() => void baseline.refetch()} />
            ) : baseline.isPending ? (
              <InlineLoading label="读取对比基准" />
            ) : (
              <PromptDiff
                key={`${baseline.data.id}/${version.id}`}
                before={baseline.data.body}
                after={edited}
                title={template.name}
                beforeLabel={`基准 V${baseline.data.revision}`}
                afterLabel={working ? "当前修改" : `当前 V${version.revision}`}
              />
            )}
          </div>
        )}
        <div hidden={view !== "preview"}>
          {template.integration === "shared" ? (
            <p className="p-4 text-sm text-secondary">
              公共层随任务模板一起编译。公共层草稿须经过跨任务评测。
            </p>
          ) : (
            <PromptPreviewPanel
              key={version.id}
              version={version}
              working={!!working}
              input={sample}
              setSample={setSample}
            />
          )}
        </div>
        {view === "review" &&
          (working ? (
            <p className="p-4 text-sm text-warning">请先保存修改或放弃修改，再进行评测与发布。</p>
          ) : (
            <PromptReviewPanel
              key={version.id}
              templates={templates}
              template={template}
              version={version}
              history={history}
              onSelect={chooseVersion}
              onEdit={() => {
                revealEditorStart();
                setView("editor");
              }}
              onChanged={() => {
                setSelectedVersion(null);
                setCopy(null);
              }}
            />
          ))}
        {view === "runs" && <PromptRunsPanel template={template} />}
      </section>
      <aside hidden={focused} className="min-w-0 space-y-3">
        <section className={cn(panel, "p-4")}>
          <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold">
            <Braces className="size-4 text-accent" /> 模型与变量
          </h3>
          <dl className="space-y-3 text-sm">
            <div className="flex items-center justify-between gap-2">
              <dt className="shrink-0 text-secondary">模型角色</dt>
              <dd className="break-all text-ink">{version.model_role || "共享规则"}</dd>
            </div>
            <div className="flex items-center justify-between gap-2">
              <dt className="shrink-0 text-secondary">支持模式</dt>
              <dd className="flex flex-wrap justify-end gap-1">
                {version.allowed_modes.length
                  ? version.allowed_modes.map((mode) => (
                      <Badge key={mode} className="break-all">
                        {mode}
                      </Badge>
                    ))
                  : "随任务配置"}
              </dd>
            </div>
            <div>
              <dt className="text-secondary">必填变量</dt>
              <dd className="mt-1.5 flex flex-wrap gap-1">
                {version.required_payload_keys.length
                  ? version.required_payload_keys.map((key) => (
                      <Badge key={key} className="break-all font-mono">
                        {key}
                      </Badge>
                    ))
                  : "随任务配置"}
              </dd>
            </div>
          </dl>
          {version.schema_ref ? (
            <Dialog key={version.id}>
              <DialogTrigger asChild>
                <Button
                  size="compact"
                  variant="ghost"
                  className="mt-3 w-full justify-between border-border px-2 text-accent"
                >
                  查看输出结构 <ChevronRight />
                </Button>
              </DialogTrigger>
              <DialogContent variant="regular">
                <DialogHeader>
                  <DialogTitle icon={Braces}>输出结构</DialogTitle>
                  <DialogDescription>
                    {template.name} · V{version.revision}
                  </DialogDescription>
                </DialogHeader>
                <DialogBody>
                  <p className="break-all font-mono text-xs text-secondary">{version.schema_ref}</p>
                  <pre className="whitespace-pre-wrap break-words rounded-md bg-surface-muted p-3 text-xs leading-5">
                    {JSON.stringify(version.output_schema, null, 2)}
                  </pre>
                </DialogBody>
              </DialogContent>
            </Dialog>
          ) : (
            <p className="mt-3 text-xs text-secondary">输出结构随任务配置</p>
          )}
        </section>
        {!historyOpen && versionHistory}
      </aside>
    </div>
  );
}

function TemplateGroups({
  matches,
  current,
  searching,
  onSelect,
  onClear,
}: {
  matches: PromptTemplate[];
  current: PromptTemplate | undefined;
  searching: boolean;
  onSelect: (item: PromptTemplate) => void;
  onClear: () => void;
}) {
  // 目录折叠状态跟随应用标签，搜索期间的开合只对当前关键词有效。
  const [expanded, setExpanded] = useTabState<
    Partial<Record<PromptTemplate["integration"], boolean>>
  >("prompt-groups", {});
  const [searchCollapsed, setSearchCollapsed] = useState<PromptTemplate["integration"][]>([]);
  return (
    <div className="max-h-64 overflow-y-auto overscroll-contain lg:max-h-[max(16rem,calc(100dvh-320px))]">
      {groups.map((group) => {
        const templates = matches.filter((item) => item.integration === group);
        if (!templates.length) return null;
        const open = searching
          ? !searchCollapsed.includes(group)
          : (expanded[group] ??
            (group === "pilot" || group === "offline" || group === current?.integration));
        return (
          <section key={group} className="border-b border-border py-1 first:pt-0 last:border-0">
            <h3>
              <Button
                size="compact"
                variant="ghost"
                className="w-full justify-start gap-1.5 px-2"
                aria-expanded={open}
                onClick={() => {
                  if (searching)
                    setSearchCollapsed(
                      open
                        ? [...searchCollapsed, group]
                        : searchCollapsed.filter((key) => key !== group),
                    );
                  else setExpanded({ ...expanded, [group]: !open });
                }}
              >
                <ChevronRight className={cn("transition-transform", open && "rotate-90")} />
                {integrations[group]}
                <span className="ml-auto tabular-nums text-secondary">{templates.length}</span>
              </Button>
            </h3>
            {open && (
              <div className="space-y-0.5 pb-1">
                {templates.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    title={`${item.name}（${item.key}）`}
                    aria-pressed={current?.id === item.id}
                    className={cn(
                      "flex w-full items-center gap-2 rounded-md border p-2 text-left hover:bg-surface-muted aria-pressed:hover:bg-accent/10",
                      item.id === current?.id
                        ? "border-accent/40 bg-accent/5"
                        : "border-transparent",
                    )}
                    onClick={() => onSelect(item)}
                  >
                    <span className="min-w-0 flex-1 truncate text-sm font-medium text-ink">
                      {item.name}
                    </span>
                    {current?.id === item.id && <Check className="size-4 shrink-0 text-accent" />}
                  </button>
                ))}
              </div>
            )}
          </section>
        );
      })}
      {!matches.length && (
        <div className="py-4 text-center text-sm text-secondary">
          <p>未找到匹配模板</p>
          <Button variant="ghost" size="compact" className="text-accent" onClick={onClear}>
            清空搜索条件
          </Button>
        </div>
      )}
    </div>
  );
}

export function PromptsPage() {
  const { templateId } = useParams();
  const navigate = useNavigate();
  const [search, setSearch] = useTabState("prompt-search", "");
  const [directoryOpen, setDirectoryOpen] = useState(false);
  const [focused, setFocused] = useState(false);
  const [selected, setSelected] = useTabState<string | null>("prompt-template", null);
  const [version, setVersion] = useTabState<string | null>("prompt-version", null);
  const [copy, setCopy] = useTabState<Copy | null>("prompt-editor", null);
  const saving = useIsMutating({ mutationKey: ["prompt-draft-save"] }) > 0;
  const [discard, setDiscard] = useState<(() => void) | null>(null);
  const query = useQuery({ queryKey: templateKey, queryFn: ({ signal }) => listPrompts(signal) });
  const items = query.data ?? [];
  const current =
    items.find((item) => item.id === (templateId ?? selected)) ??
    (!templateId ? (items.find((item) => item.integration === "pilot") ?? items[0]) : undefined);
  const keyword = search.trim().toLowerCase();
  const matches = items.filter((item) =>
    `${item.key} ${item.name}`.toLowerCase().includes(keyword),
  );

  useEffect(() => {
    if (!copy) return;
    const beforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", beforeUnload);
    return () => window.removeEventListener("beforeunload", beforeUnload);
  }, [copy]);

  function askDiscard(action: () => void) {
    if (saving) return;
    if (copy) setDiscard(() => action);
    else action();
  }

  function selectTemplate(item: PromptTemplate) {
    if (current?.id === item.id) setDirectoryOpen(false);
    else
      askDiscard(() => {
        setCopy(null);
        setDirectoryOpen(false);
        setVersion(null);
        if (templateId) void navigate(`/prompts/${item.id}`);
        else setSelected(item.id);
      });
  }

  const actions = (
    <>
      <Dialog>
        <DialogTrigger asChild>
          <Button
            size="compact"
            variant="ghost"
            aria-label="使用帮助"
            title="使用帮助"
            className="px-2"
          >
            <CircleHelp />
            <span className="hidden sm:inline">使用帮助</span>
          </Button>
        </DialogTrigger>
        <DialogContent variant="form">
          <DialogHeader>
            <DialogTitle icon={CircleHelp}>提示词工程使用帮助</DialogTitle>
            <DialogDescription>按名称或编号搜索模板，点击版本标记切换版本。</DialogDescription>
          </DialogHeader>
          <DialogBody className="text-sm text-secondary">
            <h3 className="font-medium text-ink">编辑和预览</h3>
            <p>
              修改正文并填写说明后，按 Ctrl + S 或 ⌘ + S
              保存草稿。草稿不影响已发布版本。编译预览只检查已保存版本，不调用模型。
            </p>
            <p>
              在正文中按 Ctrl + F 或 ⌘ + F 查找，Enter 跳到下一处，Shift + Enter
              返回上一处。查找区分大小写，替换内容留空会删除匹配文字。按 Esc
              先关闭查找，再退出放大编辑。
            </p>
            <h3 className="font-medium text-ink">版本对比</h3>
            <p>
              左侧选择基准，右侧跟随当前编辑版本。未保存时可直接对比当前修改。在差异区按 F7
              跳到下一处，Shift + F7 返回上一处。新增、删除按行统计，连续变化的多行合并为一处。
            </p>
            <h3 className="font-medium text-ink">评测和发布</h3>
            <p>{releaseNotice}</p>
            <p>实际试用模型由运行配置、授权及预算决定。公共规则的草稿需要跨任务评测。</p>
          </DialogBody>
        </DialogContent>
      </Dialog>
      {current && (
        <Button
          size="compact"
          aria-pressed={focused}
          title={focused ? "退出专注" : "专注模式"}
          onClick={() => setFocused(!focused)}
        >
          {focused ? <Minimize2 /> : <Maximize2 />}
          <span className="max-[360px]:sr-only">{focused ? "退出专注" : "专注模式"}</span>
        </Button>
      )}
    </>
  );

  return (
    <div className="min-w-0 space-y-4">
      {templateId ? (
        <DetailPageHeader actions={actions} title={current?.name ?? "提示词模板详情"} />
      ) : (
        <PageHeader description="">{actions}</PageHeader>
      )}

      {query.isPending ? (
        <PanelLoading label="读取提示词目录" />
      ) : query.isError ? (
        <ReadFailure name="提示词目录" retry={() => void query.refetch()} />
      ) : !items.length ? (
        <div className={cn(panel, "p-6 text-sm text-secondary")}>
          暂无已注册模板，请检查 AI Worker 的模板导入状态。
        </div>
      ) : (
        <div
          className={cn("grid items-start gap-3", !focused && "lg:grid-cols-[252px_minmax(0,1fr)]")}
        >
          <aside
            hidden={focused && !!current}
            aria-label="模板目录"
            className={cn(panel, "min-w-0 p-3")}
          >
            <div className="flex items-center justify-between gap-2">
              <PanelHeading icon={FolderTree} className="hidden text-sm text-ink lg:flex">
                模板目录
              </PanelHeading>
              <Button
                className="lg:hidden"
                variant="ghost"
                size="compact"
                aria-expanded={directoryOpen || !current}
                disabled={!current}
                onClick={() => setDirectoryOpen(!directoryOpen)}
              >
                <FolderTree aria-hidden className="text-accent" />
                模板目录
                <ChevronDown className={cn(directoryOpen && "rotate-180")} />
              </Button>
              <span className="text-xs text-secondary tabular-nums" aria-live="polite">
                {keyword ? `${matches.length} / ${items.length}` : items.length} 个模板
              </span>
            </div>
            <div className={cn("mt-3", !directoryOpen && current && "hidden lg:block")}>
              <div className="relative mb-3">
                <Search className="pointer-events-none absolute left-3 top-2.5 size-4 text-muted" />
                <Input
                  aria-label="搜索提示词"
                  className="pl-9 pr-9"
                  placeholder="搜索模板名称或编号"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
                {search && (
                  <Button
                    size="iconCompact"
                    variant="ghost"
                    aria-label="清空搜索"
                    className="absolute right-0.5 top-0.5"
                    onClick={() => setSearch("")}
                  >
                    <X />
                  </Button>
                )}
              </div>
              <TemplateGroups
                key={keyword}
                searching={!!keyword}
                matches={matches}
                current={current}
                onSelect={selectTemplate}
                onClear={() => setSearch("")}
              />
            </div>
          </aside>
          {current ? (
            <PromptEditor
              key={current.id}
              focused={focused}
              templates={items}
              template={current}
              copy={copy}
              setCopy={setCopy}
              selectedVersion={version}
              setSelectedVersion={setVersion}
              askDiscard={askDiscard}
            />
          ) : (
            <div className={cn(panel, "p-5 text-sm text-secondary")}>
              指定模板不存在，请从目录选择。
            </div>
          )}
        </div>
      )}
      <Dialog
        open={discard !== null}
        onOpenChange={(open) => {
          if (!open) setDiscard(null);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={TriangleAlert}>放弃未保存的修改？</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>当前修改尚未保存为草稿。</DialogDescription>
          </DialogBody>
          <DialogFooter>
            <DialogClose asChild>
              <Button>继续编辑</Button>
            </DialogClose>
            <Button
              variant="danger"
              onClick={() => {
                discard?.();
                setDiscard(null);
              }}
            >
              放弃修改
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
