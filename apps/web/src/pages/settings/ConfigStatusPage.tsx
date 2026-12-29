import { CircleGauge, RefreshCw, SlidersHorizontal } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link, useLocation } from "react-router-dom";
import type { Credential } from "../../api/credentials";
import type { ExternalServicesState } from "../../api/externalServices";
import type { Notice } from "../../api/notifications";
import { PanelLoading } from "../../components/Loading";
import { PanelHeading } from "../../components/PanelHeader";
import { usePlatformAuthPanel } from "../../components/platformAuthContext";
import { ReadFailure } from "../../components/ReadFailure";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import {
  checkReasons,
  credentialLabel,
  platformOrder,
  platformNames,
} from "../../lib/platformAuthorization";
import { systemStatus } from "../../lib/systemStatus";
import { useNotificationHealth } from "../../lib/useNotificationHealth";
import { formatBeijingTime, formatBytes, formatMoney } from "../../lib/utils";
import { useTabState } from "../../stores/tabState";
import { NoticeSource } from "../NotificationsPage";
import { useNoticeList } from "../useNoticeList";
import {
  readinessOrder,
  readinessTone,
  supportsRuntime,
  useReadiness,
  type ReadinessItem,
} from "./configReadiness";
import { DeepSeekKey } from "./DeepSeekCredentialCard";
import { SourceSettings } from "./ExternalServicesPage";
import { FinancialKey } from "./FinancialCredential";
import { RuntimeAction } from "./RuntimePage";
import { RecentChanges } from "./SystemEvidence";
import {
  verifiedBackup,
  useOverview,
  useServiceHealth,
  useSystemSnapshot,
  usePlatformStatus,
} from "./systemQueries";

type Readiness = ReturnType<typeof useReadiness>;

function ConfigRow({
  item,
  data,
  config,
}: {
  item: ReadinessItem;
  data: ExternalServicesState;
  config: Readiness;
}) {
  const { target, status } = item;
  const service = data.catalog.find((entry) =>
    supportsRuntime(target)
      ? entry.provider === "deepseek" && entry.key === target
      : entry.provider === target &&
        (target !== "longbridge" || entry.key === "longbridge.financial"),
  );
  const state = config.runtime?.find((row) => row.key === target);
  const record = config.financial?.find((row) => row.provider === target);
  const [draft] = useTabState<unknown>("service-runtime-draft:" + target, null);
  const name =
    target === "longbridge"
      ? "长桥"
      : target === "hithink"
        ? "同花顺"
        : target === "tushare"
          ? "Tushare"
          : "";
  const hint =
    status === "已生效"
      ? {
          deepseek: "转写和分析共用",
          "deepseek.asr": "直播和作品",
          "deepseek.flash": "校对、分段和分析",
          "deepseek.pro": "选用 Pro 的任务",
          hithink: "",
          tushare: "",
          longbridge: "",
        }[target]
      : status === "本机可读取" || (name && status === "未配置") || item.unavailable
        ? ""
        : item.detail;
  const row = (
    <>
      <div className="min-w-0 flex-1 basis-36 space-y-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
          <h3 className="font-medium">{item.title}</h3>
          {name && <span className="text-secondary">{name}</span>}
          <StatusBadge tone={readinessTone(status)}>{status}</StatusBadge>
          {!!draft && <StatusBadge tone="warning">有未发布参数</StatusBadge>}
          {hint && <span className="text-xs leading-5 text-secondary">{hint}</span>}
        </div>
      </div>
      {item.unavailable ? (
        <span tabIndex={-1} data-service-target={target} className="text-xs text-warning">
          目录或凭据状态不完整，请重新核对
        </span>
      ) : target === "deepseek" && config.shared ? (
        <DeepSeekKey data={data} state={config.shared} name={item.title} />
      ) : supportsRuntime(target) && service ? (
        <RuntimeAction
          service={service}
          serviceKey={target}
          state={state}
          activity={data.activity?.filter((a) =>
            service.registration_ids.includes(a.registration_id),
          )}
        />
      ) : service && record ? (
        <FinancialKey key={target} data={data} state={record} service={service} />
      ) : null}
    </>
  );
  return target === data.a_share_provider && !item.unavailable ? (
    <SourceSettings data={data}>{row}</SourceSettings>
  ) : (
    <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">{row}</div>
  );
}

function PlatformStatus({
  credentials,
  verification,
}: {
  credentials: Credential[];
  verification: Notice | undefined;
}) {
  const { setPanel } = usePlatformAuthPanel();
  return (
    <div className="grid divide-y divide-border @2xl:grid-cols-2 @2xl:divide-x @2xl:divide-y-0">
      {platformOrder.map((platform) => {
        const item = credentials.find((row) => row.platform === platform);
        const issue = platform === "douyin" ? verification : undefined;
        const warning = !!issue || item?.state !== "valid";
        const reason =
          issue?.body ?? (warning && item?.check_reason ? checkReasons[item.check_reason] : "");
        const action = item?.requires_scan ? "扫码授权" : "管理授权";
        return (
          <div key={platform} className="flex flex-wrap items-center gap-2 px-4 py-3">
            <div className="min-w-0 flex-1 basis-32">
              <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                {!issue && platformNames[platform]}
                <StatusBadge tone={warning ? "warning" : "success"}>
                  {issue?.title ?? (item ? credentialLabel(item) : "状态未知")}
                </StatusBadge>
              </div>
              {reason && <p className="mt-1 text-xs leading-5 text-secondary">{reason}</p>}
            </div>
            <Button
              size="compact"
              aria-label={platformNames[platform] + action}
              className="pointer-coarse:min-h-11"
              onClick={() => setPanel(platform)}
            >
              {action}
            </Button>
          </div>
        );
      })}
    </div>
  );
}

function today(data: ExternalServicesState | undefined) {
  const totals = data?.settlements?.filter((item) => item.period === "day");
  if (totals?.length)
    return totals.map((item) => formatMoney(item.amount, item.currency)).join(" / ");
  return data?.budget ? formatMoney(data.budget.day_spent, data.budget.currency) : "未核实";
}

function Summary({ name, value, to }: { name: string; value: string; to: string }) {
  return (
    <Link
      to={to}
      className="min-w-0 rounded-control px-2 py-2 text-xs text-secondary hover:bg-surface-muted focus-visible:outline-accent"
    >
      {name}
      <span className="mt-1 block text-sm font-medium wrap-anywhere text-ink">{value}</span>
    </Link>
  );
}

export function ConfigStatusPage() {
  const { health, service, ready: available, fake } = useServiceHealth();
  const { query: auth, credentials } = usePlatformStatus(fake, available);
  const { query: activity, snapshot } = useSystemSnapshot();
  const inspection = useNotificationHealth();
  const status = systemStatus(service, inspection.state, inspection.stats);
  const needsInspection = inspection.state === "attention";
  const notices = useNoticeList("active", needsInspection);
  const page =
    needsInspection && notices.isSuccess && !notices.isPaused ? notices.data.pages[0] : undefined;
  const active = page?.items.filter((item) => !item.resolved_at) ?? [];
  const verification = credentials
    ? active.find(
        (item) =>
          item.reason === "AUTH_VERIFY" && item.target === "auth" && item.platform === "douyin",
      )
    : undefined;
  const issues = active.filter((item) => item !== verification);
  const overview = useOverview();
  const evidence = overview.isSuccess && !overview.isPaused ? overview.data : undefined;
  const space = evidence?.space;
  const verified = verifiedBackup(evidence);
  const live = Array.isArray(snapshot?.live_sessions)
    ? snapshot.live_sessions.filter((item) => item.recording_state === "RECORDING")
    : undefined;
  const config = useReadiness(available, true);
  const { label, items, billing, loading, retry, retrying, data } = config;
  const unknown = billing?.unknown_calls;
  const refreshing =
    retrying ||
    health.isFetching ||
    overview.isFetching ||
    inspection.query.isFetching ||
    notices.isFetching ||
    auth.isFetching ||
    activity.isFetching;
  function refresh() {
    void health.refetch();
    void overview.refetch();
    void activity.refetch();
    void inspection.query.refetch();
    if (needsInspection) void notices.refetch();
    if (available) {
      retry();
      void auth.refetch();
    }
  }
  const ordered = [...items].sort((a, b) => readinessOrder[a.status] - readinessOrder[b.status]);
  const returned: unknown = useLocation().state;
  const list = useRef<HTMLDivElement>(null);
  const focused = useRef(false);
  useEffect(() => {
    if (
      !returned ||
      typeof returned !== "object" ||
      !("configTarget" in returned) ||
      focused.current
    )
      return;
    const row = items.find((item) => item.target === returned.configTarget);
    if (!row) return;
    const target = list.current?.querySelector<HTMLElement>(
      '[data-service-target="' + row.target + '"]',
    );
    if (target) {
      focused.current = true;
      target.focus();
    }
  }, [items, returned]);
  return (
    <div ref={list} className="@container space-y-4">
      <section className="surface-panel divide-y divide-border">
        <div>
          <div className="flex flex-wrap items-center gap-2 px-4 pt-4">
            <PanelHeading icon={CircleGauge}>系统概况</PanelHeading>
            <StatusBadge
              tone={
                status.tone === "unknown"
                  ? "warning"
                  : status.tone === "pending"
                    ? "neutral"
                    : status.tone
              }
            >
              {status.tone === "success"
                ? "巡检正常"
                : needsInspection && available
                  ? String(inspection.stats?.active) + " 项待处理"
                  : status.label}
            </StatusBadge>
            {fake && <span className="text-xs text-warning">模拟环境</span>}
            <span className="text-xs text-secondary @max-md:order-last @max-md:w-full">
              {inspection.lastCheck}
            </span>
            <Button
              className="ml-auto pointer-coarse:min-h-11"
              size="compact"
              onClick={refresh}
              loading={refreshing}
              disabled={refreshing}
            >
              <RefreshCw aria-hidden />
              重新核对
            </Button>
          </div>
          <div className="grid grid-cols-2 gap-1 p-2 @2xl:grid-cols-4">
            <Summary
              name="直播录制"
              value={
                live
                  ? live.length
                    ? String(live.length) + " 场录制中"
                    : "当前无录制"
                  : "录制状态未知"
              }
              to="/live"
            />
            <Summary name="今日已结算" value={today(billing)} to="/settings/billing" />
            <Summary
              name="录制盘"
              value={
                space
                  ? formatBytes(space.free) + " 可用"
                  : overview.isLoading
                    ? "核对中"
                    : "空间未核实"
              }
              to="/settings/storage"
            />
            <Summary
              name={verified ? "本机备份 · 已验证" : "最近成功备份"}
              value={
                evidence?.last_backup_at
                  ? formatBeijingTime(evidence.last_backup_at)
                  : evidence
                    ? "暂无记录"
                    : "未核实"
              }
              to="/settings/storage?tab=backups"
            />
          </div>
        </div>
        {credentials ? (
          <PlatformStatus credentials={credentials} verification={verification} />
        ) : (
          available &&
          !auth.isLoading && (
            <div className="px-4 py-3">
              <ReadFailure name="平台授权" retry={() => void auth.refetch()} />
            </div>
          )
        )}
        {issues.slice(0, 3).map((item) => (
          <article key={item.id} className="flex flex-wrap items-center gap-2 px-4 py-3">
            <div className="min-w-0 flex-1 basis-56 wrap-anywhere">
              <h3 className="text-sm font-medium">{item.title}</h3>
              <p className="mt-1 text-xs leading-5 text-secondary">{item.body}</p>
            </div>
            <NoticeSource item={item} />
          </article>
        ))}
        {needsInspection && notices.isLoading ? (
          <PanelLoading label="读取待处理事项" />
        ) : (
          ((needsInspection &&
            (!page ||
              !!page.next_cursor ||
              issues.length > 3 ||
              active.length !== inspection.stats?.active)) ||
            !available ||
            inspection.state === "unknown") && (
            <Link
              className="block px-4 py-3 text-sm text-accent hover:underline"
              to="/settings/health"
            >
              {needsInspection && page ? "查看全部巡检记录" : "运行状态未核实，查看详情"}
            </Link>
          )
        )}
        {!!unknown && (
          <Link
            className="block px-4 py-3 text-sm text-warning hover:underline"
            to="/settings/billing?tab=unknown"
          >
            {unknown} 笔费用待核实，查看账单
          </Link>
        )}
        {space &&
          space.pressure !== "normal" &&
          !issues.slice(0, 3).some((item) => item.reason.startsWith("MEDIA_SPACE_")) && (
            <Link
              className="block px-4 py-3 text-sm text-warning hover:underline"
              to="/settings/storage"
            >
              {space.pressure === "critical" ? "录制盘空间紧急" : "录制盘空间预警"}，查看占用
            </Link>
          )}
        {evidence?.backup?.state === "failed" && (
          <Link
            className="block px-4 py-3 text-sm text-warning hover:underline"
            to="/settings/storage?tab=backups"
          >
            上次备份失败，查看备份记录
          </Link>
        )}
        {(overview.isError || overview.isPaused) && (
          <ReadFailure
            name="空间、备份与变更记录"
            retry={() => void overview.refetch()}
            retrying={overview.isFetching}
          />
        )}
      </section>
      <section aria-label="常用配置" className="surface-panel divide-y divide-border">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
          <PanelHeading icon={SlidersHorizontal}>常用配置</PanelHeading>
          {available && label !== "配置已核对" && label !== "配置异常" && (
            <StatusBadge tone={loading ? "neutral" : "warning"}>{label}</StatusBadge>
          )}
        </div>
        {loading || service === "pending" ? (
          <PanelLoading label="读取配置状态" />
        ) : !available || !data || !items.length ? (
          <div className="px-4 py-3">
            <ReadFailure
              name={available ? "配置状态" : "本机服务"}
              message={
                available ? "配置状态未知，请重新核对。" : "本机服务未就绪，暂时无法判断配置状态。"
              }
              retry={refresh}
              retrying={refreshing}
            />
          </div>
        ) : (
          <>
            {ordered.map((item) => (
              <ConfigRow
                key={item.target === data.a_share_provider ? "a-share" : item.target}
                data={data}
                item={item}
                config={config}
              />
            ))}
            {items.some((item) => item.status === "未配置") && (
              <p className="px-4 py-3 text-xs leading-5 text-secondary">
                缺少密钥时，相关服务会等待配置。录制和已有内容仍可使用。
              </p>
            )}
            <details className="px-4 text-xs leading-5 text-secondary">
              <summary className="cursor-pointer py-3">版本与核对详情</summary>
              <dl className="space-y-2 pb-3">
                {items
                  .filter((item) => item.status === "已生效" || item.status === "本机可读取")
                  .map((item) => (
                    <div key={item.target} className="flex flex-wrap justify-between gap-2">
                      <dt>{item.title}</dt>
                      <dd>{item.detail}</dd>
                    </div>
                  ))}
              </dl>
              <p className="pb-3">
                “已生效”按后台共享加载记录核对，未逐个确认工作进程。“本机可读取”只说明本机能解密完整凭据，未联网调用财经服务。
                {billing?.as_of && " 更新于 " + formatBeijingTime(billing.as_of)}
              </p>
            </details>
          </>
        )}
      </section>
      {evidence && <RecentChanges changes={evidence.changes} />}
    </div>
  );
}
