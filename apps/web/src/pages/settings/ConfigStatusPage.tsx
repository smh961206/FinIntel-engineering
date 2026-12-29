import { CircleGauge, ChevronRight, KeyRound, RefreshCw, Settings2 } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link, useLocation } from "react-router-dom";

import { systemStatus } from "../../lib/systemStatus";
import { useNotificationHealth } from "../../lib/useNotificationHealth";
import { credentialLabel, platformOrder, platformNames } from "../../lib/platformAuthorization";
import {
  useOverview,
  useServiceHealth,
  useSystemSnapshot,
  usePlatformStatus,
} from "./systemQueries";
import { RecentChanges } from "./SystemEvidence";
import { PanelHeading } from "../../components/PanelHeader";
import { ReadFailure } from "../../components/ReadFailure";
import type { ServiceTarget } from "../../components/settingsNavigation";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { PanelLoading } from "../../components/Loading";
import { formatBeijingTime, formatBytes } from "../../lib/utils";
import { readinessOrder, readinessTone, useReadiness, type ReadinessItem } from "./configReadiness";

const impact: Record<ServiceTarget, string> = {
  deepseek: "共享密钥影响语音转写和模型分析",
  "deepseek.asr": "直播与作品音频转写",
  "deepseek.flash": "校对、分段和直播分析",
  "deepseek.pro": "选用 Pro 的模板和升级任务",
  hithink: "当前 A 股行情与财报查询",
  tushare: "当前 A 股行情与财报查询",
  longbridge: "港美股只读查询",
};

function StatusRow({ item }: { item: ReadinessItem }) {
  const manage = !item.target.startsWith("deepseek.");
  const action = manage ? "管理密钥" : "查看配置";
  return (
    <div className="flex min-w-0 flex-wrap items-center justify-between gap-3 px-4 py-3">
      <div className="min-w-0 flex-1 basis-52 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-medium">{item.title}</h3>
          <StatusBadge tone={readinessTone(item.status)}>{item.status}</StatusBadge>
        </div>
        <div className="flex flex-wrap gap-x-2 text-xs leading-5 text-secondary">
          <span>{item.detail}</span>
          {item.status !== "已生效" && <span className="text-muted">{impact[item.target]}</span>}
        </div>
      </div>
      {item.unavailable ? (
        <span className="text-xs text-muted" tabIndex={-1} data-config-target={item.target}>
          目录或凭据状态不完整，请重新核对
        </span>
      ) : (
        <Button asChild size="compact" variant="secondary" className="pointer-coarse:min-h-11">
          <Link
            to={
              (manage ? "/settings/providers?service=" : "/settings/runtime?service=") + item.target
            }
            state={{ from: "config-status" }}
            data-config-target={item.target}
            aria-label={item.title + " · " + action}
          >
            {manage ? <KeyRound aria-hidden /> : <Settings2 aria-hidden />}
            {action}
          </Link>
        </Button>
      )}
    </div>
  );
}

function Action({
  title,
  label,
  to,
  warning = false,
}: {
  title: string;
  label: string;
  to: string;
  warning?: boolean;
}) {
  return (
    <Link
      to={to}
      className="flex min-h-11 flex-wrap items-center gap-x-3 gap-y-1 px-4 py-3 text-sm hover:bg-surface-muted focus-visible:outline-accent"
    >
      <span className="min-w-0 flex-1 basis-32">{title}</span>
      <span className={warning ? "text-xs text-warning" : "text-xs text-secondary"}>{label}</span>
      <ChevronRight aria-hidden className="size-4 text-muted" />
    </Link>
  );
}

export function ConfigStatusPage() {
  const { health, service, ready: available, fake } = useServiceHealth();
  const { query: auth, credentials } = usePlatformStatus(fake, available);
  const { query: activity, snapshot } = useSystemSnapshot();
  const inspection = useNotificationHealth();
  const status = systemStatus(service, inspection.state, inspection.stats);
  const overview = useOverview();
  const evidence = overview.isSuccess && !overview.isPaused ? overview.data : undefined;
  const space = evidence?.space;
  const live = Array.isArray(snapshot?.live_sessions)
    ? snapshot.live_sessions.filter((item) => item.recording_state === "RECORDING")
    : undefined;
  const { label, items, billing, loading, retry, retrying } = useReadiness(available, true);
  const unknown = billing?.unknown_calls;
  const waiting = credentials
    ? platformOrder.filter(
        (key) => credentials.find((item) => item.platform === key)?.state !== "valid",
      )
    : [];
  const refreshing =
    retrying ||
    health.isFetching ||
    overview.isFetching ||
    inspection.query.isFetching ||
    auth.isFetching ||
    activity.isFetching;
  function refresh() {
    void health.refetch();
    void overview.refetch();
    void activity.refetch();
    void inspection.query.refetch();
    if (available) {
      retry();
      void auth.refetch();
    }
  }
  const ordered = [...items].sort((a, b) => readinessOrder[a.status] - readinessOrder[b.status]);
  const active = ordered.filter((item) => item.status === "已生效");
  const saved = ordered.filter((item) => item.savedOnly && !item.unavailable);
  const attention = ordered.filter((item) => item.status !== "已生效" && !saved.includes(item));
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
    focused.current = true;
    const target = list.current?.querySelector<HTMLElement>(
      '[data-config-target="' + row.target + '"]',
    );
    const details = target?.closest("details");
    if (details) details.open = true;
    target?.focus();
  }, [items, returned]);
  const attentionRequired =
    attention.length > 0 ||
    waiting.length > 0 ||
    !!unknown ||
    inspection.state === "attention" ||
    (space && space.pressure !== "normal") ||
    evidence?.backup?.state === "failed";
  return (
    <div ref={list} className="@container space-y-4">
      <section className="surface-panel">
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
            {status.tone === "success" ? "巡检正常" : status.label}
          </StatusBadge>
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
        <div className="flex flex-wrap gap-x-4 gap-y-1 px-4 pt-2 pb-4 text-xs text-secondary">
          <Link to="/live" className="hover:underline">
            {live
              ? live.length
                ? String(live.length) + " 场录制中"
                : "当前无录制"
              : "录制状态未知"}
          </Link>
          <span>{inspection.lastCheck}</span>
          {fake && <span className="text-warning">模拟环境</span>}
        </div>
        <div className="divide-y divide-border border-t border-border">
          <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
            <h3 className="text-sm font-medium">需要我处理</h3>
            {available && (
              <StatusBadge
                tone={label === "配置已生效" ? "success" : loading ? "neutral" : "warning"}
              >
                {label}
              </StatusBadge>
            )}
          </div>
          {waiting.map((key) => {
            const user = credentials?.find((item) => item.platform === key);
            return (
              <Action
                key={key}
                title={platformNames[key] + "授权"}
                label={user ? credentialLabel(user) : "状态未知"}
                to={"/settings/platforms?platform=" + key}
                warning
              />
            );
          })}
          {available && !credentials && !auth.isLoading && (
            <Action title="平台授权未核实" label="检查授权" to="/settings/platforms" warning />
          )}
          {!!unknown && (
            <Action
              title={String(unknown) + " 笔费用待核实"}
              label="去核对"
              to="/settings/billing?tab=unknown"
              warning
            />
          )}
          {status.tone !== "success" && (
            <Action
              title={inspection.state === "attention" ? "业务异常" : "运行健康"}
              label={inspection.state === "attention" ? "查看影响与处理办法" : "查看核验结果"}
              to="/settings/health"
              warning
            />
          )}
          {space && space.pressure !== "normal" && (
            <Action
              title={space.pressure === "critical" ? "录制盘空间紧急" : "录制盘空间预警"}
              label={"剩余 " + formatBytes(space.free)}
              to="/settings/storage"
              warning
            />
          )}
          {evidence?.backup?.state === "failed" && (
            <Action
              title="上次备份失败"
              label="查看备份记录"
              to="/settings/storage?tab=backups"
              warning
            />
          )}
          {loading || service === "pending" ? (
            <PanelLoading label="读取配置状态" />
          ) : !available || !items.length ? (
            <div className="px-4 py-3">
              <ReadFailure
                name={available ? "配置状态" : "本机服务"}
                message={
                  available
                    ? "配置状态未知，请重新核对。"
                    : "本机服务未就绪，暂时无法判断配置状态。"
                }
                retry={refresh}
                retrying={refreshing}
              />
            </div>
          ) : attention.length > 0 ? (
            <section aria-label="需关注的配置" className="divide-y divide-border">
              {attention.map((item) => (
                <StatusRow key={item.target} item={item} />
              ))}
              {items.some((item) => item.status === "未配置") && (
                <p className="px-4 py-3 text-xs leading-5 text-secondary">
                  缺少密钥时，相关服务会等待配置。录制和已有内容仍可使用。
                </p>
              )}
            </section>
          ) : (
            !attentionRequired &&
            status.tone === "success" &&
            credentials &&
            evidence && (
              <p className="px-4 py-3 text-sm text-secondary">
                {saved.length
                  ? "已保存的财经凭据尚无加载记录，可在下方查看。"
                  : "当前巡检和配置没有待处理项。"}
              </p>
            )
          )}
        </div>
      </section>
      <section
        aria-label="配置与维护"
        className="surface-panel divide-y divide-border overflow-hidden"
      >
        {active.length + saved.length > 0 && (
          <details>
            <summary className="flex min-h-11 cursor-pointer items-center justify-between gap-2 px-4 py-3 text-sm hover:bg-surface-muted">
              配置与加载
              <span className="ml-auto text-right text-xs text-secondary">
                {[
                  active.length ? String(active.length) + " 项已生效" : "",
                  saved.length ? String(saved.length) + " 项待核实" : "",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
              <ChevronRight aria-hidden className="size-4 text-muted [[open]>&]:rotate-90" />
            </summary>
            {saved.map((item) => (
              <StatusRow key={item.target} item={item} />
            ))}
            <section
              aria-label="已生效的配置"
              className="divide-y divide-border border-t border-border"
            >
              {active.map((item) => (
                <StatusRow key={item.target} item={item} />
              ))}
              <p className="px-4 py-3 text-xs text-secondary">
                按后台共享记录核对，无法逐个确认工作进程。
                {billing?.as_of && " 服务快照 " + formatBeijingTime(billing.as_of)}
              </p>
            </section>
          </details>
        )}
        {status.tone === "success" && (
          <Action
            title="运行健康"
            label={inspection.state === "ok" ? "查看巡检" : "查看详情"}
            to="/settings/health"
          />
        )}
        <Action
          title="录制盘"
          label={
            space ? formatBytes(space.free) + " 可用" : overview.isLoading ? "核对中" : "空间未核实"
          }
          to="/settings/storage"
        />
        <Action
          title="最近成功备份"
          label={
            evidence?.last_backup_at
              ? formatBeijingTime(evidence.last_backup_at)
              : evidence
                ? "暂无记录"
                : "未核实"
          }
          to="/settings/storage?tab=backups"
        />
      </section>
      {evidence && <RecentChanges changes={evidence.changes} />}
      {(overview.isError || overview.isPaused) && (
        <ReadFailure
          name="空间、备份与变更记录"
          retry={() => void overview.refetch()}
          retrying={overview.isFetching}
        />
      )}
    </div>
  );
}
