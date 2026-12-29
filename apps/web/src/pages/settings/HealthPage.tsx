import { Activity, ChevronDown, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import type { Notice } from "../../api/notifications";
import { Pagination } from "../../components/Pagination";
import { PanelHeading } from "../../components/PanelHeader";
import { ReadFailure } from "../../components/ReadFailure";
import { ServiceComponents } from "../../components/ServiceDetails";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { ContentTab, ContentTabs } from "../../components/ui/content-tabs";
import { systemStatus } from "../../lib/systemStatus";
import { useNotificationHealth } from "../../lib/useNotificationHealth";
import { cursorPageItems, useCursorPagination } from "../../lib/usePagination";
import { formatBeijingTime } from "../../lib/utils";
import { useSseCoordinator } from "../../sse/SseCoordinator";
import { sseLabels } from "../../sse/labels";
import { useTabState } from "../../stores/tabState";
import { NoticeSource } from "../NotificationsPage";
import { useNoticeList, noticePageSize } from "../useNoticeList";
import { useServiceHealth, useSystemSnapshot } from "./systemQueries";

function area(item: Notice) {
  if (item.reason.startsWith("MEDIA_SPACE_")) return "存储与数据";
  if (item.target === "auth" || item.target === "monitors") return "平台访问";
  if (item.target === "billing") return "用量与费用";
  if (item.reason.startsWith("RECORDING_") || item.reason === "PIPELINE_AUDIO_INPUT_FAILED")
    return "直播录制";
  if (item.target === "live") return "转写分析";
  return item.target === "task" ? "AI 与任务" : "基础服务";
}

export function HealthPage() {
  const { service, health } = useServiceHealth();
  const { state, stats, lastCheck, query } = useNotificationHealth();
  const { label, tone } = systemStatus(service, state, stats);
  const { query: snapshotQuery, snapshot } = useSystemSnapshot();
  const sse = useSseCoordinator();
  const [filter, setFilter] = useTabState<"active" | "resolved">(
    "settings.health.filter",
    "active",
  );
  const list = useNoticeList(filter);
  const pagination = useCursorPagination("settings.health.page", filter, list, noticePageSize);
  const records = cursorPageItems(list.data?.pages ?? [], pagination.page);
  const refreshing =
    health.isFetching || query.isFetching || list.isFetching || snapshotQuery.isFetching;
  const components = service !== "error" ? health.data : undefined;
  function check() {
    void health.refetch();
    void query.refetch();
    void list.refetch();
    void snapshotQuery.refetch();
  }
  return (
    <div className="space-y-4">
      <section className="surface-panel">
        <div className="flex flex-wrap items-center gap-2 px-4 pt-4">
          <PanelHeading icon={Activity}>运行健康</PanelHeading>
          <StatusBadge
            tone={tone === "unknown" ? "warning" : tone === "pending" ? "neutral" : tone}
          >
            {tone === "success" ? "巡检正常" : label}
          </StatusBadge>
          <Button
            size="compact"
            className="ml-auto pointer-coarse:min-h-11"
            disabled={refreshing}
            loading={refreshing}
            onClick={check}
          >
            <RefreshCw aria-hidden />
            本机自检
          </Button>
        </div>
        <div className="flex flex-wrap gap-x-4 gap-y-1 px-4 pt-2 pb-4 text-xs text-secondary">
          <span>自动巡检 · {lastCheck}</span>
          {state === "unknown" && <span className="text-warning">结果缺失或已过期</span>}
          <span>自检只读本机状态，不访问外部平台。</span>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 border-y border-border px-3 py-2">
          <ContentTabs aria-label="异常记录">
            <ContentTab
              className="pointer-coarse:min-h-11"
              active={filter === "active"}
              onClick={() => setFilter("active")}
            >
              未解除
            </ContentTab>
            <ContentTab
              className="pointer-coarse:min-h-11"
              active={filter === "resolved"}
              onClick={() => setFilter("resolved")}
            >
              已解除
            </ContentTab>
          </ContentTabs>
          <Link
            to={"/notifications?filter=" + filter}
            className="inline-flex items-center pr-1 text-xs text-accent hover:underline pointer-coarse:min-h-11"
          >
            通知中心
          </Link>
        </div>
        {(list.isError && !list.isFetchNextPageError) || list.isPaused ? (
          <div className="p-4">
            <ReadFailure
              name="异常记录"
              retry={() => void list.refetch()}
              retrying={list.isFetching}
            />
          </div>
        ) : list.isLoading ? (
          <p className="p-4 text-sm text-secondary" role="status">
            读取巡检记录…
          </p>
        ) : records.length ? (
          <div className="divide-y divide-border">
            {records.map((item) => (
              <article
                key={item.id}
                className="flex min-w-0 flex-wrap items-center gap-3 px-4 py-3"
              >
                <div className="min-w-0 flex-1 basis-64 space-y-1 wrap-anywhere">
                  <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                    <StatusBadge
                      tone={
                        item.resolved_at
                          ? "neutral"
                          : item.severity === "critical"
                            ? "danger"
                            : "warning"
                      }
                    >
                      {area(item)}
                    </StatusBadge>
                    <h3>{item.title}</h3>
                  </div>
                  <p className="text-xs leading-5 text-secondary">
                    {item.resolved_at ? item.resolution || "已解除" : item.body}
                  </p>
                  <p className="text-xs text-muted">
                    首次 {formatBeijingTime(item.created_at)} ·{" "}
                    {item.resolved_at
                      ? "解除 " + formatBeijingTime(item.resolved_at)
                      : "最近 " + formatBeijingTime(item.last_seen_at)}
                  </p>
                </div>
                {(item.target !== "system" || item.reason.startsWith("MEDIA_SPACE_")) && (
                  <NoticeSource item={item} />
                )}
              </article>
            ))}
          </div>
        ) : (
          <p className="p-4 text-sm text-secondary">
            {filter === "resolved"
              ? "暂无已解除记录。"
              : state === "ok"
                ? "当前巡检未发现待处理异常。"
                : "暂无未解除记录，当前健康状态仍待核实。"}
          </p>
        )}
        {((pagination.controls.count ?? 1) > 1 || pagination.controls.canNext) && (
          <Pagination {...pagination.controls} />
        )}
      </section>
      <section className="surface-panel divide-y divide-border text-sm">
        <details className="group px-4" open={service === "degraded" || service === "error"}>
          <summary className="flex min-h-11 cursor-pointer flex-wrap items-center gap-2 py-3 font-medium">
            基础服务
            <span className="ml-auto text-xs font-normal text-secondary">
              {components?.at ? formatBeijingTime(components.at, "exact") : ""} ·{" "}
              {service === "ok"
                ? "正常"
                : service === "pending"
                  ? "检查中"
                  : service === "degraded"
                    ? "异常"
                    : "未知"}
            </span>
            <ChevronDown aria-hidden className="size-4 group-open:rotate-180" />
          </summary>
          {components ? (
            <ServiceComponents items={components.components} health={components} />
          ) : (
            service === "error" && (
              <div className="pb-4">
                <ReadFailure
                  name="基础服务"
                  retry={() => void health.refetch()}
                  retrying={health.isFetching}
                />
              </div>
            )
          )}
        </details>
        <div className="flex flex-wrap justify-between gap-2 px-4 py-3">
          <span>实时连接</span>
          <span className="text-secondary">{sseLabels[sse.status]}</span>
        </div>
        <div className="flex flex-wrap justify-between gap-2 px-4 py-3">
          <span>运行快照</span>
          {snapshot ? (
            <div className="flex flex-wrap gap-3">
              <Link className="text-accent hover:underline" to="/live">
                未结束直播 {snapshot.live_sessions.length}
              </Link>
              <Link className="text-accent hover:underline" to="/tasks">
                活跃任务 {snapshot.active_tasks.length}
              </Link>
            </div>
          ) : (
            <span className="text-secondary">暂不可用</span>
          )}
        </div>
      </section>
    </div>
  );
}
