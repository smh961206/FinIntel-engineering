import { DatabaseBackup, HardDrive, Radio, RefreshCw, Wallet, type LucideIcon } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link, useLocation } from "react-router-dom";
import type { ExternalServicesState } from "../../api/externalServices";
import type { Notice } from "../../api/notifications";
import { PanelLoading } from "../../components/Loading";
import { ReadFailure } from "../../components/ReadFailure";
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
import { NoticeSource } from "../NotificationsPage";
import { useNoticeList } from "../useNoticeList";
import { readinessOrder, useReadiness } from "./configReadiness";
import { Disclosure, SectionTitle, StatusMessage } from "./SettingsUi";
import { RecentChanges } from "./SystemEvidence";
import {
  verifiedBackup,
  useOverview,
  useServiceHealth,
  usePlatformStatus,
  useSystemSnapshot,
} from "./systemQueries";

function spent(data: ExternalServicesState | undefined, period: "day" | "month") {
  const totals = data?.settlements?.filter((item) => item.period === period);
  if (totals?.length)
    return totals.map((item) => formatMoney(item.amount, item.currency)).join(" / ");
  return data?.budget
    ? formatMoney(
        period === "day" ? data.budget.day_spent : data.budget.month_spent,
        data.budget.currency,
      )
    : "未核实";
}
function Metric({
  icon: Icon,
  title,
  value,
  aside,
}: {
  icon: LucideIcon;
  title: string;
  value: string;
  aside?: string;
}) {
  return (
    <div className="min-w-0 px-3 even:border-l even:border-border @sm:px-5 @2xl:not-first:border-l @2xl:not-first:border-border">
      <dt className="flex items-center gap-1.5 text-[13px] text-secondary">
        <Icon aria-hidden className="size-4" />
        {title}
      </dt>
      <dd className="mt-1.5 text-xl font-semibold wrap-anywhere tabular-nums @2xl:text-2xl">
        {value}
      </dd>
      {aside && <dd className="mt-1 text-xs leading-5 wrap-anywhere text-secondary">{aside}</dd>}
    </div>
  );
}
function Action({ to, label }: { to: string; label: string }) {
  const link = useRef<HTMLAnchorElement>(null);
  const state: unknown = useLocation().state;
  useEffect(() => {
    if (
      state &&
      typeof state === "object" &&
      "configTarget" in state &&
      typeof state.configTarget === "string" &&
      to === "/settings/providers?service=" + state.configTarget
    )
      link.current?.focus();
  }, [state, to]);
  return (
    <Button asChild size="compact" variant="primary">
      <Link ref={link} to={to} state={{ settingsFrom: "status" }}>
        {label}
      </Link>
    </Button>
  );
}
export function IssueAction({ item, from }: { item: Notice; from: "health" | "status" }) {
  if (item.target === "auth" && item.platform)
    return (
      <Button asChild variant="primary" size="compact">
        <Link to={"/settings/platforms?platform=" + item.platform} state={{ settingsFrom: from }}>
          {item.reason === "AUTH_VERIFY" || item.reason === "SESSION_VERIFY"
            ? "去验证"
            : "查看授权"}
        </Link>
      </Button>
    );
  if (item.target === "system") {
    if (item.reason.startsWith("MEDIA_SPACE_"))
      return (
        <Button asChild size="compact">
          <Link to="/settings/storage" state={{ settingsFrom: from }}>
            查看存储空间
          </Link>
        </Button>
      );
    return from === "status" ? <Action to="/settings/health" label="查看诊断" /> : null;
  }
  return <NoticeSource item={item} />;
}
export function ConfigStatusPage() {
  const { health, service, ready, fake } = useServiceHealth();
  const auth = usePlatformStatus(fake, ready);
  const { query: activity, snapshot } = useSystemSnapshot();
  const inspection = useNotificationHealth();
  const status = systemStatus(service, inspection.state, inspection.stats);
  const needs = inspection.state === "attention";
  const notices = useNoticeList("active", needs);
  const page = needs && notices.isSuccess && !notices.isPaused ? notices.data.pages[0] : undefined;
  const issues = (page?.items.filter((item) => !item.resolved_at) ?? []).sort(
    (a, b) => Number(b.severity === "critical") - Number(a.severity === "critical"),
  );
  const overview = useOverview();
  const evidence = overview.isSuccess && !overview.isPaused ? overview.data : undefined;
  const space = evidence?.space;
  const verified = verifiedBackup(evidence);
  const live = snapshot?.live_sessions.filter((item) => item.recording_state === "RECORDING");
  const config = useReadiness(ready, true);
  const { billing } = config;
  const missing = config.items
    .filter((item) => item.status !== "已生效" && item.status !== "本机可读取")
    .sort((a, b) => readinessOrder[a.status] - readinessOrder[b.status]);
  const firstMissing = missing[0];
  const alerts = platformOrder.flatMap((p) => {
    const entry = auth.credentials?.find((c) => c.platform === p);
    if (
      !entry ||
      entry.state === "valid" ||
      issues.some((item) => item.target === "auth" && item.platform === p)
    )
      return [];
    return [entry];
  });
  const refreshing =
    config.retrying ||
    [health, overview, inspection.query, notices, auth.query, activity].some((q) => q.isFetching);
  function refresh() {
    for (const q of [health, overview, activity, inspection.query]) void q.refetch();
    if (needs) void notices.refetch();
    if (ready) {
      config.retry();
      void auth.query.refetch();
    }
  }
  const loading =
    service === "pending" ||
    config.loading ||
    inspection.state === "pending" ||
    (needs && notices.isLoading);
  const readyForSummary =
    ready && !!evidence && !!live && !!auth.credentials && !!config.data && !!space;
  const normal =
    readyForSummary &&
    status.tone === "success" &&
    !missing.length &&
    !alerts.length &&
    space.pressure === "normal" &&
    evidence.backup?.state !== "failed" &&
    evidence.restore?.state !== "failed" &&
    !live.some((item) => item.recording_input_stalled) &&
    billing?.unknown_calls === 0;
  const backup = evidence?.last_backup_at ? formatBeijingTime(evidence.last_backup_at) : "";
  return (
    <div className="space-y-5">
      <SectionTitle title="系统概况" sub={(fake ? "模拟环境 · " : "") + inspection.lastCheck}>
        <Button size="compact" onClick={refresh} loading={refreshing}>
          <RefreshCw aria-hidden />
          重新检查
        </Button>
      </SectionTitle>
      <div className="space-y-2.5">
        {loading ? (
          <PanelLoading label="读取运行状态" />
        ) : normal ? (
          <StatusMessage ok title="系统运行正常" description="最近一次巡检未发现需要处理的问题。" />
        ) : null}
        {((!ready && service !== "pending") || inspection.state === "unknown") && (
          <StatusMessage
            title={status.label}
            description="未取得有效的本机服务或巡检结果，请重新检查。"
            action={<Action to="/settings/health" label="查看诊断" />}
          />
        )}
        {issues.slice(0, 3).map((item) => (
          <StatusMessage
            key={item.id}
            title={item.title}
            description={item.body}
            action={<IssueAction item={item} from="status" />}
          />
        ))}
        {needs &&
          !notices.isLoading &&
          (!page ||
            page.next_cursor ||
            issues.length > 3 ||
            issues.length !== inspection.stats?.active) && (
            <Link
              className="block text-sm text-accent hover:underline"
              to="/settings/health"
              state={{ settingsFrom: "status" }}
            >
              {page ? "查看全部巡检记录" : "巡检记录未核实，查看详情"}
            </Link>
          )}
        {alerts.map((entry) => (
          <StatusMessage
            key={entry.platform}
            title={platformNames[entry.platform] + " · " + credentialLabel(entry)}
            description={
              entry.check_reason
                ? checkReasons[entry.check_reason]
                : entry.requires_scan
                  ? "扫码后才能继续使用该平台身份。"
                  : "请查看该平台的访问状态。"
            }
            action={
              <Action to={"/settings/platforms?platform=" + entry.platform} label="查看授权" />
            }
          />
        ))}
        {firstMissing && (
          <StatusMessage
            title={firstMissing.title + " · " + firstMissing.status}
            description={
              <>
                <span>{firstMissing.detail}</span>
                {firstMissing.status === "未配置" && "。录制和已有内容仍可使用。"}
                {missing.length > 1 && ` 另有 ${missing.length - 1} 项待核对。`}
                {missing.some((m) => m.unavailable) && " 目录或凭据状态不完整，请重新核对。"}
              </>
            }
            action={
              <Action
                to={
                  firstMissing.unavailable
                    ? "/settings/providers"
                    : "/settings/providers?service=" + firstMissing.target
                }
                label="查看服务"
              />
            }
          />
        )}
        {space &&
          space.pressure !== "normal" &&
          !issues.slice(0, 3).some((item) => item.reason.startsWith("MEDIA_SPACE_")) && (
            <StatusMessage
              title={space.pressure === "critical" ? "录制盘空间紧急" : "录制盘空间预警"}
              action={<Action to="/settings/storage" label="查看占用" />}
            />
          )}
        {live?.some((item) => item.recording_input_stalled) &&
          !issues.some((item) => item.reason.startsWith("RECORDING_")) && (
            <StatusMessage
              title="录制输入停滞"
              action={<Action to="/settings/health" label="查看诊断" />}
            />
          )}
        {evidence?.restore?.state === "failed" && (
          <StatusMessage
            title="上次恢复失败"
            action={<Action to="/settings/storage?tab=backups" label="查看恢复记录" />}
          />
        )}
        {evidence?.backup?.state === "failed" && (
          <StatusMessage
            title="上次备份失败"
            action={<Action to="/settings/storage?tab=backups" label="查看备份记录" />}
          />
        )}
        {ready && !loading && !readyForSummary && (
          <ReadFailure
            name={
              !config.data
                ? "配置状态"
                : !auth.credentials
                  ? "平台授权"
                  : !live
                    ? "录制状态"
                    : "空间、备份与变更记录"
            }
            retry={refresh}
            retrying={refreshing}
          />
        )}
      </div>
      <dl className="surface-panel grid grid-cols-2 gap-y-5 py-5 @2xl:grid-cols-4">
        <Metric
          icon={Radio}
          title="正在录制"
          value={live ? String(live.length) + " 场" : "未核实"}
          aside={
            live?.length
              ? [...new Set(live.map((item) => platformNames[item.platform]))].join("、")
              : live
                ? "当前无录制"
                : "录制状态未知"
          }
        />
        <Metric
          icon={Wallet}
          title="今日费用"
          value={spent(billing, "day")}
          aside={"本月 " + spent(billing, "month")}
        />
        <Metric
          icon={HardDrive}
          title="剩余空间"
          value={space ? formatBytes(space.free) : "未核实"}
          aside={space ? "总容量 " + formatBytes(space.total) : "录制盘"}
        />
        <Metric
          icon={DatabaseBackup}
          title="最近备份"
          value={backup ? (backup.split(" ").at(-1) ?? backup) : evidence ? "暂无记录" : "未核实"}
          aside={
            backup
              ? (backup.split(" ")[0] ?? backup) + (verified ? " · 恢复已验证" : " · 备份成功")
              : "最近成功备份"
          }
        />
      </dl>
      {!!billing?.unknown_calls && (
        <Link
          className="block text-sm text-warning hover:underline"
          to="/settings/billing?tab=unknown"
          state={{ settingsFrom: "status" }}
        >
          {billing.unknown_calls} 笔费用待核实，查看账单
        </Link>
      )}
      <div>
        {!!live?.length && (
          <Disclosure title="查看正在录制的直播" aside={String(live.length) + " 场"}>
            {live.map((item) => (
              <Link
                key={item.id}
                to={"/live/" + item.id}
                className="flex flex-wrap items-center gap-2 py-2 hover:text-accent"
              >
                <span className="text-xs text-secondary">{platformNames[item.platform]}</span>
                {item.platform_nickname || item.creator_name || "直播间"}
                {item.title && " · " + item.title}
              </Link>
            ))}
          </Disclosure>
        )}
        {evidence && <RecentChanges changes={evidence.changes} />}
      </div>
    </div>
  );
}
