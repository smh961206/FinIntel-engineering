import { DraftRecovery } from "../../components/DraftRecovery";
import { SectionTitle, SettingGroup, SettingRow } from "./SettingsUi";
import { DraftDiscardAction, DraftDiscardConfirmation } from "../../components/DraftDiscard";
import { useSaveShortcut } from "../../lib/useSaveShortcut";
import { VersionedEditorHeader } from "../../components/VersionedEditorHeader";
import { VersionHistoryTag } from "../../components/VersionHistoryTag";
import { VersionRollbackButton } from "../../components/VersionRollbackButton";
import { VersionHistorySheet } from "../../components/VersionHistorySheet";
import { discardEffect, useHistoryDiscard } from "../../lib/useHistoryDiscard";
import { usePagination } from "../../lib/usePagination";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  TriangleAlert,
  ChevronDown,
  ChartCandlestick,
  ArrowLeft,
  CircleAlert,
  Save,
  Check,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router-dom";
import {
  loadDeepSeekCredential,
  loadExternalServices,
  loadFinancialCredentials,
  discardExternalPolicyDraft,
  loadPolicyHistory,
  publishExternalPolicyDraft,
  rollbackExternalPolicy,
  saveExternalPolicyDraft,
  type ExternalServicesState,
  type PolicyVersion,
  type ServicePolicy,
  loadRuntimeConfig,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { Button } from "../../components/ui/button";
import { Badge, StatusBadge } from "../../components/ui/badge";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
} from "../../components/ui/dialog";
import { PanelLoading } from "../../components/Loading";
import { formatBeijingTime, newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";
import { useTabState } from "../../stores/tabState";
import { ServiceDetails } from "./ServiceDetails";
import { readServiceTarget } from "../../components/settingsNavigation";
import { useVisibleRecords } from "../useCallLookup";
import { FinancialCredential } from "./FinancialCredential";
import { DeepSeekCredentialCard } from "./DeepSeekCredentialCard";
import { configurationItems, financialReadiness } from "./configReadiness";

const root = ["external-services"] as const;
type DiscardRequest = { revision: number; key: string };
type Draft = {
  base: number;
  policy: ServicePolicy;
  key: string;
  saved?: PolicyVersion | null;
  dirty?: boolean;
};
const statusLabels = {
  draft: "草稿",
  published: "已发布",
  retired: "历史版本",
  discarded: "已丢弃",
} as const;

function openPolicy(policy: ServicePolicy, source: ExternalServicesState["a_share_provider"]) {
  return {
    ...policy,
    a_share_provider: policy.a_share_provider ?? source,
    paused: false,
    disabled_provider_ids: [],
    disabled_service_keys: [],
    scope: "authorized" as const,
    scope_ids: [],
    daily_limit: null,
    monthly_limit: null,
  };
}

function billingNote(provider: string) {
  if (provider === "hithink") return "免费，不计费";
  if (provider === "tushare") return "包年，不计费";
  if (provider === "longbridge") return "不计费";
  return null;
}

function PolicyWorkspace({ data }: { data: ExternalServicesState }) {
  const { csrfToken, isCurrentSession } = useSession();
  const client = useQueryClient();
  const saveButton = useSaveShortcut();
  const [draft, setDraft] = useTabState<Draft | null>("external-service-policy-draft", null);
  const [sourceOpen, setSourceOpen] = useState(() => draft !== null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const historyTrigger = useRef<HTMLButtonElement>(null);
  const [archivedHistory, setArchivedHistory] = useState(false);
  const [preview, setPreview] = useState<PolicyVersion | null>(null);
  const [discard, setDiscard] = useState<(() => void) | null>(null);
  const [discardDraft, setDiscardDraft] = useState<DiscardRequest | null>(null);
  const [notice, setNotice] = useState("");
  const published = data.published;
  const [restoredKey] = useState(() => draft?.key);
  const restore = draft?.key === restoredKey && draft?.dirty === false ? draft.saved : null;
  const history = useQuery({
    refetchOnMount: restore ? "always" : true,
    queryKey: [...root, "history"],
    queryFn: ({ signal }) => loadPolicyHistory(signal),
  });
  const confirmed =
    restore && history.isSuccess && history.isFetchedAfterMount
      ? history.data.items.find(
          (version) =>
            version.revision === restore.revision &&
            version.state === "draft" &&
            (version.base_revision ?? published.revision) === draft?.base,
        )
      : undefined;
  const working = restore
    ? confirmed && draft
      ? {
          ...draft,
          saved: confirmed,
          policy: openPolicy(
            {
              ...confirmed.policy,
              routes: confirmed.policy.routes ?? published.policy.routes ?? {},
            },
            data.a_share_provider,
          ),
        }
      : null
    : draft
      ? { ...draft, saved: draft.saved ?? null, dirty: draft.dirty ?? true }
      : null;
  const policy = preview?.policy ?? working?.policy ?? published.policy;
  const selected = policy.a_share_provider ?? data.a_share_provider;
  const stale = working !== null && working.base !== published.revision;
  const saved = working?.saved?.state === "draft" ? working.saved : null;
  const displayed = preview ?? saved ?? published;
  const credentials = useQuery({
    queryKey: ["external-services", "financial-credentials"],
    queryFn: ({ signal }) => loadFinancialCredentials(signal),
  });
  const deepseek = useQuery({
    queryKey: ["external-services", "deepseek-credential"],
    queryFn: ({ signal }) => loadDeepSeekCredential(signal),
    refetchInterval: 10000,
  });
  const shared = deepseek.isSuccess && !deepseek.isPaused ? deepseek.data : undefined;
  const financial = credentials.isSuccess && !credentials.isPaused ? credentials.data : undefined;
  const runtime = useQuery({
    queryKey: [...root, "runtime-config"],
    queryFn: ({ signal }) => loadRuntimeConfig(signal),
    refetchInterval: 10000,
    enabled: !!shared?.credential_configured,
  });
  const readiness =
    shared && runtime.isSuccess && !runtime.isPaused
      ? configurationItems(
          data.a_share_provider,
          shared,
          financial ?? [],
          runtime.data,
          data.catalog,
        )
      : [];
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const serviceTarget = readServiceTarget(searchParams);
  const from: unknown = location.state;
  const fromStatus =
    !!from && typeof from === "object" && "from" in from && from.from === "config-status";
  const workspace = useRef<HTMLDivElement>(null);
  const visited = useRef<string | null>(null);
  const targetLoading = serviceTarget?.startsWith("deepseek")
    ? deepseek.isPending
    : credentials.isPending;
  const [missed, setMissed] = useState("");
  useEffect(() => {
    if (!serviceTarget || visited.current === location.key) return;
    const stop = () => {
      visited.current = location.key;
    };
    if (targetLoading || (restore && !confirmed)) {
      const events = new AbortController();
      for (const name of ["keydown", "pointerdown", "wheel", "touchstart", "focusin"]) {
        window.addEventListener(name, stop, { capture: true, signal: events.signal });
      }
      return () => events.abort();
    }
    stop();
    const target = workspace.current?.querySelector<HTMLElement>(
      '[data-service-target="' + serviceTarget + '"]',
    );
    if (!target || target.matches(":disabled")) {
      setMissed(location.key);
      return;
    }
    for (let parent = target.parentElement; parent; parent = parent.parentElement) {
      if (parent instanceof HTMLDetailsElement) parent.open = true;
    }
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "center" });
  }, [serviceTarget, location.key, targetLoading, restore, confirmed]);
  const historyItems = (history.data?.items ?? []).filter((item) =>
    archivedHistory ? item.state === "discarded" : item.state !== "discarded",
  );
  const historyPage = usePagination(
    historyItems,
    archivedHistory ? "services.policy.discarded.page" : "services.policy.history.page",
    "",
    10,
  );
  const { discarded, markDiscarded } = useHistoryDiscard(historyOpen, historyPage.items);
  const saving = useMutation({
    mutationKey: ["save-draft", "external-service-policy-draft"],
    mutationFn: (value: Draft) =>
      saveExternalPolicyDraft(
        value.base,
        openPolicy(value.policy, data.a_share_provider),
        csrfToken,
        value.key,
      ),
    onSuccess: (version) => {
      if (!isCurrentSession()) return;
      setDraft({
        base: version.base_revision ?? published.revision,
        policy: version.policy,
        saved: version,
        dirty: false,
        key: newIdempotencyKey(),
      });
      // 用户只执行一次“保存设置”；保存成功后立即发布，不再要求二次确认。
      publishing.mutate(version);
    },
  });
  const publishing = useMutation({
    mutationFn: (version: PolicyVersion) =>
      publishExternalPolicyDraft(version.revision, csrfToken, newIdempotencyKey()),
    onSuccess: async (version) => {
      if (!isCurrentSession()) return;
      client.setQueryData<ExternalServicesState>(root, (current) =>
        current
          ? {
              ...current,
              published: version,
              a_share_provider: version.policy.a_share_provider ?? current.a_share_provider,
            }
          : current,
      );
      setPreview(null);
      setDraft(null);
      setSourceOpen(false);
      setNotice("设置已保存并发布为 V" + String(version.revision) + "，已有调用记录保留。");
      void client.invalidateQueries({ queryKey: ["system", "overview"] });
      await client.invalidateQueries({ queryKey: root });
    },
  });
  const discarding = useMutation({
    mutationFn: ({ revision, key }: DiscardRequest) =>
      discardExternalPolicyDraft(revision, csrfToken, key),
    onSuccess: async (_, { revision }) => {
      if (!isCurrentSession()) return;
      if (saved?.revision === revision) {
        setDraft(null);
        saving.reset();
        publishing.reset();
      }
      setDiscardDraft(null);
      if (historyOpen) markDiscarded(revision);
      else setNotice(`已丢弃草稿 V${revision}`);
      await client.invalidateQueries({ queryKey: [...root, "history"] });
    },
  });
  function confirmDiscard(revision: number) {
    discarding.reset();
    setDiscardDraft({ revision, key: newIdempotencyKey() });
  }
  const pending = saving.isPending || publishing.isPending || discarding.isPending;
  const discardThen = (action: () => void) => {
    if (working?.dirty) setDiscard(() => action);
    else action();
  };
  const update = (next: ServicePolicy) => {
    if (preview) return;
    const normalized = openPolicy(next, data.a_share_provider);
    const savedDraft = working?.saved?.state === "draft" ? working.saved : null;
    const savedSource = savedDraft
      ? openPolicy(savedDraft.policy, data.a_share_provider).a_share_provider
      : null;
    if (savedDraft && normalized.a_share_provider === savedSource) {
      setDraft({
        base: working?.base ?? published.revision,
        policy: normalized,
        saved: savedDraft,
        dirty: false,
        key: newIdempotencyKey(),
      });
    } else if (
      !savedDraft &&
      normalized.a_share_provider === (published.policy.a_share_provider ?? data.a_share_provider)
    ) {
      setDraft(null);
    } else {
      setDraft({
        base: working ? working.base : published.revision,
        policy: normalized,
        saved: savedDraft,
        dirty: true,
        key: newIdempotencyKey(),
      });
    }
    saving.reset();
    publishing.reset();
    setNotice("");
  };
  const loadVersion = (version: PolicyVersion) => {
    if (version.state === "draft") {
      setPreview(null);
      setDraft({
        base: version.base_revision ?? published.revision,
        policy: openPolicy(
          { ...version.policy, routes: version.policy.routes ?? published.policy.routes ?? {} },
          data.a_share_provider,
        ),
        saved: version,
        dirty: false,
        key: newIdempotencyKey(),
      });
    } else if (version.state === "retired") {
      setDraft(null);
      setPreview(version);
    } else {
      setPreview(null);
      setDraft(null);
    }
    setHistoryOpen(false);
    saving.reset();
    publishing.reset();
    setNotice("");
  };
  async function rollbackVersion(reason: string, key: string) {
    if (!preview) throw new Error("历史策略版本不存在");
    const target = preview;
    const rolledBack = await rollbackExternalPolicy(
      target.revision,
      { expected_published_revision: published.revision, reason },
      csrfToken,
      key,
    );
    if (!isCurrentSession()) return;
    setPreview(null);
    setDraft(null);
    setNotice(
      `已按 V${target.revision} 回滚并发布为 V${rolledBack.revision}，凭据和历史账单保持不变。`,
    );
    await client.invalidateQueries({ queryKey: root });
  }
  if (restore && !confirmed) {
    return (
      <DraftRecovery
        pending={history.isPending || history.isFetching}
        destination="设置"
        retry={() => void history.refetch()}
        onReturn={() => setDraft(null)}
      />
    );
  }
  const deepseekServices = data.catalog.filter((service) => service.provider === "deepseek");
  const financialServices = (["hithink", "tushare", "longbridge"] as const).flatMap((provider) => {
    const service = data.catalog.find(
      (entry) =>
        entry.provider === provider &&
        (provider !== "longbridge" || entry.key === "longbridge.financial"),
    );
    return service ? [service] : [];
  });
  const showSource = sourceOpen || !!preview;
  return (
    <div role="region" aria-label="服务与密钥" ref={workspace} className="space-y-5">
      <SectionTitle title="服务与密钥" />
      {fromStatus && serviceTarget && (
        <Button asChild variant="ghost" size="compact">
          <Link to="/settings/status" state={{ configTarget: serviceTarget }}>
            <ArrowLeft aria-hidden />
            返回系统概况
          </Link>
        </Button>
      )}
      {((searchParams.has("service") && !serviceTarget) || missed === location.key) && (
        <p role="alert" className="text-sm text-warning">
          无法定位该服务，请核对目录和凭据状态。
        </p>
      )}
      <SettingGroup title="AI 服务">
        <DeepSeekCredentialCard data={data} />
        {deepseekServices.length > 0 && (
          <details className="group border-t border-border">
            <summary className="flex min-h-11 cursor-pointer items-center justify-between gap-2 px-4 py-2 text-sm text-secondary hover:bg-surface-muted">
              <span>接口与计费 · {deepseekServices.length} 项</span>
              <ChevronDown aria-hidden className="size-4 group-open:rotate-180" />
            </summary>
            <div className="divide-y divide-border border-t border-border">
              {deepseekServices.map((service) => (
                <ServiceDetails
                  key={service.key}
                  service={service}
                  data={data}
                  credential={
                    !shared
                      ? "状态未知"
                      : shared.credential_configured
                        ? shared.published_revision
                          ? "共享密钥 V" + String(shared.published_revision)
                          : "版本待确认"
                        : "未配置"
                  }
                  state={
                    runtime.isSuccess && !runtime.isPaused
                      ? runtime.data.find((item) => item.key === service.key)
                      : undefined
                  }
                  readiness={readiness.find((item) => item.target === service.key)}
                />
              ))}
            </div>
          </details>
        )}
      </SettingGroup>
      <SettingGroup title="财经数据">
        <div>
          <SettingRow
            title="A 股数据来源"
            value={data.a_share_provider === "hithink" ? "同花顺" : "Tushare"}
            description={working && !showSource ? "有未发布修改" : null}
            action={
              <Button
                size="compact"
                variant="ghost"
                className="text-accent"
                aria-expanded={showSource}
                disabled={pending}
                onClick={() => {
                  setPreview(null);
                  setSourceOpen(!showSource);
                }}
              >
                {showSource ? "收起" : "切换来源"}
              </Button>
            }
          />
          {notice && !showSource && (
            <p role="status" className="px-4 pb-3 text-xs text-success">
              {notice}
            </p>
          )}
          {showSource && (
            <div className="mx-2.5 mb-2.5 rounded-lg bg-surface-muted/70">
              <div
                className={
                  working && !preview
                    ? "sticky top-0 z-10 rounded-t-panel bg-surface px-4 py-3"
                    : "px-4 py-3"
                }
              >
                <VersionedEditorHeader
                  icon={ChartCandlestick}
                  title="选择 A 股来源"
                  badges={
                    <>
                      <VersionHistoryTag
                        ref={historyTrigger}
                        tone={
                          displayed.state === "published"
                            ? "success"
                            : displayed.state === "draft"
                              ? "warning"
                              : "neutral"
                        }
                        label={`${statusLabels[displayed.state]} V${displayed.revision}`}
                        expanded={historyOpen}
                        onClick={() => setHistoryOpen(true)}
                      />
                      {saved && (
                        <DraftDiscardAction
                          revision={saved.revision}
                          disabled={!!working?.dirty || pending}
                          title={working?.dirty ? "请先保存或放弃未保存的修改" : undefined}
                          onClick={() => confirmDiscard(saved.revision)}
                        />
                      )}
                      {working?.dirty && <Badge className="text-warning">未保存修改</Badge>}
                    </>
                  }
                  status={
                    <div className="flex flex-wrap items-center gap-2">
                      {working?.dirty ? (
                        <p role="status" className="text-xs text-warning">
                          已修改 A 股来源。保存并发布后用于新请求。
                        </p>
                      ) : preview?.state === "retired" ? (
                        <p className="text-xs text-secondary">
                          当前为历史版本 V{preview.revision}。
                        </p>
                      ) : saved ? (
                        <p role="status" className="text-xs text-secondary">
                          草稿 V{saved.revision} 已保存，当前仍使用已发布 V{published.revision}
                          。点击保存设置可重试发布。
                        </p>
                      ) : null}
                      {preview?.state === "retired" && (
                        <VersionRollbackButton
                          targetRevision={preview.revision}
                          effect="新请求使用该版本，已有调用记录保留。"
                          disabled={pending}
                          disabledReason={pending ? "请等待当前操作完成" : undefined}
                          onRollback={rollbackVersion}
                        />
                      )}
                    </div>
                  }
                  actions={
                    (working?.dirty || saved) &&
                    !preview && (
                      <>
                        {working?.dirty && (
                          <Button
                            disabled={pending}
                            onClick={() =>
                              discardThen(() => {
                                setDraft(null);
                                setNotice("");
                                saving.reset();
                                publishing.reset();
                              })
                            }
                          >
                            放弃修改
                          </Button>
                        )}
                        <Button
                          ref={saveButton}
                          variant="primary"
                          disabled={pending || stale}
                          loading={pending}
                          onClick={() => {
                            if (working?.dirty) saving.mutate(working);
                            else if (saved) publishing.mutate(saved);
                          }}
                        >
                          <Save aria-hidden />
                          保存设置
                        </Button>
                      </>
                    )
                  }
                />
                {stale && (
                  <p role="alert" className="mt-3 text-sm text-warning">
                    设置已在其他页面更新，请放弃修改后重新编辑。
                  </p>
                )}
                {notice && (
                  <p role="status" className="mt-3 feedback-success">
                    {notice}
                  </p>
                )}
                {(saving.error || publishing.error) && (
                  <p role="alert" className="mt-2 text-sm text-danger">
                    {publishing.error ? "发布未确认，请核对最新版本。" : "草稿未保存。"}
                    {(saving.error ?? publishing.error)?.message}
                  </p>
                )}
              </div>
              <fieldset
                className="min-w-0 border-t border-border px-4 pb-1"
                disabled={preview !== null || pending}
              >
                <legend className="sr-only">A 股数据源（必选其一）</legend>
                <p className="pt-3 text-xs text-secondary">
                  保存后用于新查询。来源不可用时不会自动切换。
                </p>
                <div className="divide-y divide-border">
                  {(["hithink", "tushare"] as const).map((source) => {
                    const service = data.catalog.find((entry) => entry.provider === source);
                    if (!service) return null;
                    return (
                      <div key={source} className="py-2">
                        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                          <label className="flex min-h-11 min-w-0 cursor-pointer items-center gap-2">
                            <input
                              type="radio"
                              name="a-share-provider"
                              value={source}
                              aria-label={service.name}
                              className="size-4 shrink-0 accent-accent"
                              checked={selected === source}
                              onChange={() => update({ ...policy, a_share_provider: source })}
                            />
                            <span className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-medium">
                              {service.name}
                              {source === data.a_share_provider && (
                                <StatusBadge tone="accent">当前 A 股来源</StatusBadge>
                              )}
                              {source === selected && source !== data.a_share_provider && (
                                <StatusBadge tone="warning">待保存</StatusBadge>
                              )}
                              <span className="text-xs font-normal text-secondary">
                                {billingNote(source)}
                              </span>
                            </span>
                          </label>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </fieldset>
            </div>
          )}
        </div>
        {financialServices.map((service) => (
          <FinancialCredential key={service.key} data={data} service={service} />
        ))}
        <details className="group px-4">
          <summary className="flex min-h-11 cursor-pointer items-center justify-between gap-2 text-sm text-secondary">
            凭据核对与计费说明
            <ChevronDown aria-hidden className="size-4 group-open:rotate-180" />
          </summary>
          <p className="pb-2 text-xs leading-5 text-secondary">
            本机可读取只表示能解密完整凭据，未联网验证。当前来源与服务授权分别核对。
          </p>
          {financialServices.map((service) => {
            const state = financial?.find((entry) => entry.provider === service.provider);
            return (
              <ServiceDetails
                key={service.key}
                service={service}
                data={data}
                credential={
                  state?.revision ? financialReadiness(state).detail : state ? "未配置" : "状态未知"
                }
              />
            );
          })}
        </details>
      </SettingGroup>

      <Dialog open={historyOpen} onOpenChange={setHistoryOpen}>
        <VersionHistorySheet
          description="点击版本切换查看，历史版本可回滚为新发布版本。"
          archived={archivedHistory}
          onArchivedChange={setArchivedHistory}
          rows={historyPage.items}
          pagination={historyPage.controls}
          triggerRef={historyTrigger}
          query={history}
          discarded={discarded}
          busy={pending}
        >
          {(version) => {
            const state = version.state;
            const resume = state === "draft" && version.base_revision === published.revision;
            const selected =
              preview?.revision === version.revision ||
              (saved && saved.revision === version.revision) ||
              (!working &&
                !preview &&
                state === "published" &&
                version.revision === published.revision);
            return archivedHistory ? (
              <details className="rounded-md border border-border p-2 text-sm">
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
                <p className="mt-2 rounded-md bg-surface-muted p-3 text-xs">
                  A 股数据源 ·{" "}
                  {version.policy.a_share_provider === "tushare"
                    ? "Tushare"
                    : "同花顺 Financial-API"}
                </p>
              </details>
            ) : (
              <div className="flex items-start gap-1">
                <button
                  type="button"
                  aria-pressed={selected}
                  aria-label={`${statusLabels[state]} V${version.revision}`}
                  disabled={pending}
                  onClick={() => discardThen(() => loadVersion(version))}
                  className="min-w-0 flex-1 rounded-md border border-transparent p-2 text-left hover:bg-surface-muted aria-pressed:border-accent/30 aria-pressed:bg-accent/5"
                >
                  <span className="flex flex-wrap items-center gap-1.5">
                    <StatusBadge
                      tone={
                        state === "published"
                          ? "success"
                          : state === "draft"
                            ? "warning"
                            : "neutral"
                      }
                    >
                      {statusLabels[state]} V{version.revision}
                    </StatusBadge>
                    {selected && <Check className="ml-auto size-4 text-accent" />}
                  </span>
                  <span className="mt-1 block text-sm wrap-anywhere text-ink">
                    {resume
                      ? "打开草稿继续编辑"
                      : state === "retired"
                        ? "查看历史版本"
                        : state === "draft"
                          ? "查看已保存草稿"
                          : "当前发布版"}
                  </span>
                  <span className="mt-1 block text-xs text-secondary">
                    {version.policy.a_share_provider === "tushare" ? "Tushare" : "同花顺"}
                  </span>
                  {(version.created_at || version.published_at) && (
                    <time
                      dateTime={version.created_at ?? version.published_at ?? undefined}
                      className="mt-1 block text-xs text-secondary tabular-nums"
                    >
                      {formatBeijingTime(version.created_at ?? version.published_at ?? "")}
                    </time>
                  )}
                </button>
                {state === "draft" && (
                  <DraftDiscardAction
                    inHistory
                    revision={version.revision}
                    disabled={!!working?.dirty || pending}
                    title={working?.dirty ? "请先保存或放弃未保存的修改" : undefined}
                    onClick={() => confirmDiscard(version.revision)}
                  />
                )}
              </div>
            );
          }}
        </VersionHistorySheet>
      </Dialog>
      <Dialog
        open={!!discard}
        onOpenChange={(open) => {
          if (!open) setDiscard(null);
        }}
      >
        <DialogContent variant="confirm">
          <DialogHeader>
            <DialogTitle icon={TriangleAlert}>放弃修改？</DialogTitle>
          </DialogHeader>
          <DialogBody>
            <DialogDescription>当前未保存的设置修改将丢失。</DialogDescription>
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
      <Dialog
        open={!!discardDraft}
        onOpenChange={(open) => {
          if (!discarding.isPending && !open) {
            setDiscardDraft(null);
            discarding.reset();
          }
        }}
      >
        <DraftDiscardConfirmation
          revision={discardDraft?.revision}
          effect={discardEffect(discardDraft?.revision === displayed.revision, "当前发布设置")}
          error={discarding.error}
          pending={discarding.isPending}
          disabled={!discardDraft || !!working?.dirty}
          onConfirm={() => discardDraft && discarding.mutate(discardDraft)}
        />
      </Dialog>
    </div>
  );
}

export function ExternalServicesPage() {
  const location = useLocation();
  const query = useQuery({
    queryKey: root,
    queryFn: ({ signal }) => loadExternalServices(signal),
    refetchInterval: 30000,
  });
  const data = useVisibleRecords(query);
  if (location.hash === "#usage-bills") return <Navigate to="/settings/billing" replace />;
  if (query.isPending) return <PanelLoading label="读取外部服务" />;
  if (!data)
    return (
      <section className="surface-panel p-4">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold">
          <CircleAlert aria-hidden className="size-5 text-warning" />
          服务与密钥
        </h2>
        <ReadFailure
          name="外部服务"
          message={query.error?.message}
          retry={() => {
            void query.refetch();
          }}
          retrying={query.isFetching}
        />
      </section>
    );
  return (
    <>
      {(query.isError || query.isPaused) && (
        <ReadFailure
          name="外部服务"
          stale
          retry={() => void query.refetch()}
          retrying={query.isFetching}
        />
      )}
      <PolicyWorkspace data={data} />
    </>
  );
}
