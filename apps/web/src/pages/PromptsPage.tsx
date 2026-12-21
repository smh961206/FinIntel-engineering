import { PromptDiff } from "./PromptDiff";
import { Select } from "../components/ui/select";
import { Pagination } from "../components/Pagination";
import { usePagination, useCursorPagination } from "../lib/usePagination";
import {
  useInfiniteQuery,
  useIsMutating,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  Braces,
  Maximize2,
  Minimize2,
  Check,
  X,
  FileText,
  History,
  Save,
  Search,
  TestTube,
  GitCompareArrows,
  FlaskConical,
  ListChecks,
} from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import {
  listPrompts,
  listPromptVersions,
  previewPrompt,
  readPromptVersion,
  savePromptDraft,
  type PromptTemplate,
  type PromptVersion,
} from "../api/prompts";
import { PromptReviewPanel, PromptRunsPanel } from "./PromptReviewPanel";
import { DetailPageHeader } from "../components/DetailPageHeader";
import { PageHeader } from "../components/PageHeader";
import { ReadFailure } from "../components/ReadFailure";
import { Badge, StatusBadge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogClose,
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
  shared: "公共层",
  planned: "规划模板",
} as const;
const groups: PromptTemplate["integration"][] = ["pilot", "offline", "shared", "planned"];
const labels = { draft: "草稿", published: "已发布", retired: "历史版本" } as const;
const panel = "rounded-lg border border-border bg-surface";
const textarea =
  "w-full rounded-md border border-border bg-surface px-3 py-2 text-sm text-ink outline-none focus-visible:ring-2 focus-visible:ring-accent/50";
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

function PromptEditor({
  template,
  copy,
  setCopy,
  selectedVersion,
  setSelectedVersion,
  askDiscard,
  focused,
}: {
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
  const [view, setView] = useState<View>("editor");
  const [sample, setSample] = useState<string | null>(null);
  const versions = useInfiniteQuery({
    queryKey: historyKey(template.id),
    queryFn: ({ pageParam, signal }) => listPromptVersions(template.id, pageParam, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const pagination = useCursorPagination(
    "prompt.versions.page",
    template.id,
    versions.data?.pages.length ?? 0,
    versions,
  );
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
  const preview = useMutation({
    mutationFn: () => {
      if (!version) throw new Error("未选择提示词版本");
      const value: unknown = JSON.parse(sample ?? starter);
      if (!value || typeof value !== "object" || Array.isArray(value))
        throw new Error("样本必须是 JSON 对象");
      return previewPrompt(
        template.id,
        { version_id: version.id, payload: value as Record<string, unknown> },
        csrfToken,
      );
    },
  });
  const starter = JSON.stringify(
    Object.fromEntries((version?.required_payload_keys ?? []).map((key) => [key, null])),
    null,
    2,
  );

  function chooseVersion(id: string) {
    if (id === version?.id || save.isPending) return;
    askDiscard(() => {
      setCopy(null);
      setSelectedVersion(id);
      setSample(null);
      preview.reset();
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
    return (
      <div className={cn(panel, "p-5")}>
        <InlineLoading label="读取提示词版本" />
      </div>
    );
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
  return (
    <div className={cn("grid min-w-0 items-start gap-3", !focused && "xl:grid-cols-[minmax(0,1fr)_260px]")}>
      <section className={cn(panel, "min-w-0")}>
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border p-4">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="font-semibold text-ink">{template.name}</h2>
              <VersionBadge version={version} />
              {working && <Badge className="text-warning">未保存修改</Badge>}
            </div>
            <p className="mt-1 text-xs text-secondary">
              {template.key} · {integrations[template.integration]}
            </p>
          </div>
          <Button
            variant="primary"
            loading={save.isPending}
            disabled={
              !working ||
              stale ||
              !working.body.trim() ||
              !working.reason.trim() ||
              working.body === version.body
            }
            onClick={() => working && save.mutate(working)}
          >
            <Save /> 保存草稿
          </Button>
        </div>
        <div
          className="flex flex-wrap gap-1 border-b border-border bg-surface-muted/50 px-2 py-2" role="group"
          aria-label="编辑区域"
        >
          {(
            [
              { key: "editor", label: "提示词正文", icon: FileText },
              { key: "compare", label: "版本对比", icon: GitCompareArrows },
              { key: "preview", label: "编译预览", icon: TestTube },
              { key: "review", label: "评测与发布", icon: FlaskConical },
              { key: "runs", label: "执行日志", icon: ListChecks },
            ] as const
          ).map(({ key, label, icon: Icon }) => (
            <Button
              key={key}
              size="compact"
              variant="ghost" className="aria-pressed:border-accent/20 aria-pressed:bg-accent/10 aria-pressed:text-accent"
              aria-pressed={view === key}
              onClick={() => setView(key)}
            >
              <Icon />
              {label}
            </Button>
          ))}
        </div>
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
        {save.isSuccess && !working && (
          <p role="status" className="px-4 pt-3 text-sm text-success">
            草稿已保存，等待样本评测。
          </p>
        )}
        {view === "editor" && (
          <div className="space-y-3 p-4">
            <label className="block space-y-2 text-sm">
              <span className="flex items-center justify-between gap-2 font-medium text-ink">模板正文
                <span className="text-xs font-normal tabular-nums text-secondary">{edited.length.toLocaleString("zh-CN")} / 100,000</span>
              </span>
              <textarea
                aria-label="模板正文"
                spellCheck={false}
                rows={14}
                className={cn(textarea, "min-h-64 resize-y font-mono leading-6", focused ? "h-[60dvh]" : "h-[42dvh]")}
                value={edited}
                disabled={save.isPending}
                maxLength={100000}
                onChange={(event) => edit(event.target.value, working?.reason ?? "")}
              />
            </label>
            <label className="block space-y-1.5 text-sm">
              <span className="font-medium text-ink">修改说明</span>
              <Input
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
          </div>
        )}
        {view === "compare" && (
          <div className="space-y-3 p-4">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <Select
                aria-label="对比基准"
                value={baseId ?? ""}
                disabled={!history.length}
                onChange={(event) => setBaseChoice(event.target.value)}
              >
                {!baseId && <option value="">选择对比基准</option>}
                {publishedId && !history.some((row) => row.id === publishedId) && (
                  <option value={publishedId}>
                    已发布 {baseline.data?.id === publishedId && `V${baseline.data.revision}`}
                  </option>
                )}
                {history.map((row) => (
                  <option key={row.id} value={row.id}>
                    {labels[row.state]} V{row.revision}
                  </option>
                ))}
              </Select>
              <span className="text-secondary">→</span>
              <span className="font-medium">
                {working ? "未保存草稿" : `${labels[version.state]} V${version.revision}`}
              </span>
            </div>
            {!baseId ? (
              <p className="text-sm text-secondary">尚无发布版本，请选择对比基准。</p>
            ) : baseline.isError ? (
              <ReadFailure name="对比基准" retry={() => void baseline.refetch()} />
            ) : baseline.isPending ? (
              <InlineLoading label="读取对比基准" />
            ) : (
              <PromptDiff before={baseline.data.body} after={edited} />
            )}
          </div>
        )}
        {view === "preview" && (
          <div className="space-y-3 p-4">
            {template.integration === "shared" ? (
              <p className="text-sm text-secondary">
                公共层随任务模板一起编译。公共层草稿须经过跨任务评测。
              </p>
            ) : (
              <>
                <p className="text-sm text-secondary">
                  使用自行填写的 JSON
                  样本检查模板编译、必填变量和输出约束。预览仅在本地编译，不调用模型。
                </p>
                <textarea
                  aria-label="样本 JSON"
                  spellCheck={false}
                  rows={10}
                  className={cn(textarea, "font-mono")}
                  value={sample ?? starter}
                  onChange={(event) => {
                    setSample(event.target.value);
                    preview.reset();
                  }}
                />
                <Button
                  variant="primary"
                  disabled={!!working}
                  loading={preview.isPending}
                  onClick={() => preview.mutate()}
                >
                  <TestTube /> 编译检查
                </Button>
                {working && <p className="text-xs text-warning">请先保存修改，再预览草稿版本。</p>}
                {preview.isError && (
                  <p role="alert" className="text-sm text-danger">
                    {preview.error.message}
                  </p>
                )}
                {preview.data && (
                  <div className="space-y-3">
                    <StatusBadge tone="success">编译成功</StatusBadge>
                    {[
                      ["系统消息", preview.data.system_message],
                      ["样本数据消息", preview.data.data_message],
                    ].map(([label, content]) => (
                      <div key={label}>
                        <p className="mb-1 text-sm font-medium">{label}</p>
                        <pre className="max-h-96 overflow-auto rounded-md border border-border bg-surface-muted p-3 text-xs whitespace-pre-wrap break-words">
                          {content}
                        </pre>
                      </div>
                    ))}
                  </div>
                )}
              </>
            )}
          </div>
        )}
        {view === "review" &&
          (working ? (
            <p className="p-4 text-sm text-warning">请先保存修改或放弃修改，再进行评测与发布。</p>
          ) : (
            <PromptReviewPanel
              key={version.id}
              template={template}
              version={version}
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
          {template.integration === "pilot" && (
            <p className="mb-3 text-xs text-secondary">实际试用模型由运行配置、授权及预算决定。</p>
          )}
          <dl className="space-y-3 text-sm">
            <div>
              <dt className="text-xs text-secondary">模型角色</dt>
              <dd className="mt-1 break-all text-ink">{version.model_role || "共享规则"}</dd>
            </div>
            <div>
              <dt className="text-xs text-secondary">支持模式</dt>
              <dd className="mt-1 flex flex-wrap gap-1">
                {version.allowed_modes.length
                  ? version.allowed_modes.map((mode) => <Badge key={mode}>{mode}</Badge>)
                  : "随任务配置"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-secondary">必填业务变量</dt>
              <dd className="mt-1 flex flex-wrap gap-1">
                {version.required_payload_keys.length
                  ? version.required_payload_keys.map((key) => (
                      <Badge key={key} className="break-all">
                        {key}
                      </Badge>
                    ))
                  : "随任务配置"}
              </dd>
            </div>
            <div>
              <dt className="text-xs text-secondary">输出 Schema</dt>
              <dd className="mt-1 break-all text-xs text-ink">
                {version.schema_ref || "随任务配置"}
              </dd>
            </div>
          </dl>
          {version.schema_ref && (
            <details className="mt-3 text-xs">
              <summary className="cursor-pointer text-accent">查看 Schema</summary>
              <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md border border-border bg-surface-muted p-2">
                {JSON.stringify(version.output_schema, null, 2)}
              </pre>
            </details>
          )}
        </section>
        <section className={cn(panel, "p-3")}>
          <h3 className="mb-2 flex items-center gap-2 px-1 text-sm font-semibold">
            <History className="size-4 text-accent" /> 版本历史
          </h3>
          <div className="max-h-80 space-y-1 overflow-y-auto">
            {rows.map((row) => (
              <button
                key={row.id}
                type="button"
                aria-pressed={row.id === version.id}
                onClick={() => chooseVersion(row.id)}
                className={cn(
                  "w-full rounded-md border px-2 py-2 text-left hover:bg-surface-muted",
                  row.id === version.id ? "border-accent/40 bg-accent/5" : "border-transparent",
                )}
              >
                <VersionBadge version={row} />
                <p className="mt-1 text-xs text-secondary">{formatBeijingTime(row.created_at)}</p>
                {row.change_reason && (
                  <p className="mt-1 line-clamp-2 break-words text-xs text-secondary">
                    {row.change_reason}
                  </p>
                )}
              </button>
            ))}
          </div>
          <Pagination {...pagination.controls} />
        </section>
      </aside>
    </div>
  );
}

export function PromptsPage() {
  const { templateId } = useParams();
  const navigate = useNavigate();
  const [search, setSearch] = useTabState("prompt-search", "");
  const [filter, setFilter] = useTabState<PromptTemplate["integration"] | "all">("prompt-integration", "all");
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
  const results = items.filter((item) =>
    `${item.key} ${item.name}`.toLowerCase().includes(search.trim().toLowerCase()),
  );
  const matches = filter === "all" ? results : results.filter(item => item.integration === filter);
  const directory = usePagination(
    groups.flatMap((group) => matches.filter((item) => item.integration === group)),
    "prompt.directory.page",
    JSON.stringify([filter,search]),
    10,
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

  const focusToggle = current && (
    <Button size="compact" aria-pressed={focused} onClick={() => setFocused(!focused)}>
      {focused ? <Minimize2 /> : <Maximize2 />}
      {focused ? "退出专注" : "专注模式"}
    </Button>
  );

  return (
    <div className="min-w-0 space-y-4">
      {templateId ? (
        <DetailPageHeader actions={focusToggle} title={current?.name ?? "提示词模板详情"}>
          {current?.key}
        </DetailPageHeader>
      ) : (
        <PageHeader description="草稿通过历史样本评测并经人工确认后方可发布。真实模型测试受授权和预算限制，回滚保留历史版本。">
          {focusToggle}
        </PageHeader>
      )}

      {query.isPending ? (
        <InlineLoading label="读取提示词目录" />
      ) : query.isError ? (
        <ReadFailure name="提示词目录" retry={() => void query.refetch()} />
      ) : !items.length ? (
        <div className={cn(panel, "p-6 text-sm text-secondary")}>
          暂无已注册模板，请检查 AI Worker 的模板导入状态。
        </div>
      ) : (
        <div className={cn("grid items-start gap-3", !focused && "lg:grid-cols-[252px_minmax(0,1fr)]")}>
          <aside hidden={focused && !!current} aria-label="模板目录" className={cn(panel, "min-w-0 p-3")}>
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-ink">模板目录</h2>
              <span className="text-xs text-secondary tabular-nums" aria-live="polite">{matches.length} / {items.length} 个模板</span>
            </div>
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
                <Button size="iconCompact" variant="ghost" aria-label="清空搜索" className="absolute right-0.5 top-0.5" onClick={() => setSearch("")}><X /></Button>
              )}
            </div>
            <div className="mb-3 grid grid-cols-2 gap-1.5" role="group" aria-label="按接入状态筛选">
              {groups.map(group => (
                <Button key={group} size="compact" aria-pressed={filter === group}
                  className="justify-between px-2 aria-pressed:border-accent/40 aria-pressed:bg-accent/10 aria-pressed:text-accent"
                  onClick={() => setFilter(filter === group ? "all" : group)}>
                  {integrations[group]}
                  <span className="tabular-nums">{results.filter(item => item.integration === group).length}</span>
                </Button>
              ))}
            </div>
            <div key={directory.controls.page} className="max-h-52 overflow-y-auto lg:max-h-[max(16rem,calc(100dvh-420px))]">
              {groups.map((group) => {
                const templates = directory.items.filter((item) => item.integration === group);
                return (
                  templates.length > 0 && (
                    <div key={group} className="mb-3 space-y-1">
                      <h2 className="px-2 py-1 text-xs font-medium text-secondary">
                        {integrations[group]} · {matches.filter(item => item.integration === group).length}
                      </h2>
                      {templates.map((item) => (
                        <button
                          key={item.id}
                          type="button"
                          title={item.key}
                          aria-label={`${item.key} ${item.name}`}
                          aria-pressed={current?.id === item.id}
                          className={cn(
                            "flex w-full items-center gap-2 rounded-md border p-2 text-left hover:bg-surface-muted aria-pressed:hover:bg-accent/10",
                            item.id === current?.id
                              ? "border-accent/40 bg-accent/5"
                              : "border-transparent",
                          )}
                          onClick={() => {
                            if (current?.id !== item.id)
                              askDiscard(() => {
                                setCopy(null);
                                setVersion(null);
                                if (templateId) void navigate(`/prompts/${item.id}`);
                                else setSelected(item.id);
                              });
                          }}
                        >
                          <span className="min-w-0 flex-1 break-words text-sm font-medium text-ink">
                            <span className="block font-mono text-xs text-secondary">{item.key}</span>
                            {item.name}
                          </span>
                          {current?.id === item.id && <Check className="size-4 shrink-0 text-accent" />}
                        </button>
                      ))}
                    </div>
                  )
                );
              })}
              {!matches.length && <div className="py-4 text-center text-sm text-secondary"><p>未找到匹配模板</p>
                <Button variant="ghost" size="compact" className="text-accent" onClick={() => {setSearch(""); setFilter("all");}}>重置筛选</Button></div>}
            </div>
            <Pagination {...directory.controls} />
          </aside>
          {current ? (
            <PromptEditor
              key={current.id}
              focused={focused}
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
        <DialogContent height="compact">
          <DialogHeader>
            <DialogTitle>放弃未保存的修改？</DialogTitle>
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
