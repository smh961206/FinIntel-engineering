import { RefreshCw } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { Pagination } from "../../components/Pagination";
import { ReadFailure } from "../../components/ReadFailure";
import { ServiceComponents } from "../../components/ServiceDetails";
import { Button } from "../../components/ui/button";
import { systemStatus } from "../../lib/systemStatus";
import { useNotificationHealth } from "../../lib/useNotificationHealth";
import { cursorPageItems, useCursorPagination } from "../../lib/usePagination";
import { formatBeijingTime, formatBytes } from "../../lib/utils";
import { useSseCoordinator } from "../../sse/SseCoordinator";
import { sseLabels } from "../../sse/labels";
import { useNoticeList, noticePageSize } from "../useNoticeList";
import { useServiceHealth, useSystemSnapshot, useOverview } from "./systemQueries";
import {
  Disclosure,
  SectionTitle,
  SettingGroup,
  SettingRow,
  StateText,
  StatusMessage,
} from "./SettingsUi";
import { IssueAction } from "./ConfigStatusPage";

function Records({ resolved = false }: { resolved?: boolean }) {
  const filter = resolved ? "resolved" : "active";
  const list = useNoticeList(filter);
  const pagination = useCursorPagination(
    "settings.health.page." + filter,
    filter,
    list,
    noticePageSize,
  );
  const records = cursorPageItems(list.data?.pages ?? [], pagination.page);
  if ((list.isError && !list.isFetchNextPageError) || list.isPaused)
    return (
      <ReadFailure name="异常记录" retry={() => void list.refetch()} retrying={list.isFetching} />
    );
  if (!list.data)
    return (
      <p role="status" className="text-sm text-secondary">
        读取巡检记录…
      </p>
    );
  return (
    <div className="space-y-3">
      {records.length ? (
        records.map((item) =>
          resolved ? (
            <article key={item.id} className="space-y-1 border-b border-border py-3">
              <h3 className="font-medium">{item.title}</h3>
              <p className="text-xs text-secondary">
                {item.resolution || "已解除"} ·{" "}
                {item.resolved_at && formatBeijingTime(item.resolved_at)}
              </p>
              <IssueAction item={item} from="health" />
            </article>
          ) : (
            <StatusMessage
              key={item.id}
              title={item.title}
              description={
                <>
                  {item.body}
                  <p className="mt-1 text-xs">
                    首次 {formatBeijingTime(item.created_at)} · 最近{" "}
                    {formatBeijingTime(item.last_seen_at)}
                  </p>
                </>
              }
              action={<IssueAction item={item} from="health" />}
            />
          ),
        )
      ) : (
        <p className="text-sm text-secondary">
          {resolved ? "暂无已解除记录。" : "巡检结果与记录尚未同步，请稍后重新检查。"}
        </p>
      )}
      {((pagination.controls.count ?? 1) > 1 || pagination.controls.canNext) && (
        <Pagination {...pagination.controls} />
      )}
      <Link
        to={"/notifications?filter=" + filter}
        className="inline-flex min-h-8 items-center text-xs text-accent hover:underline"
      >
        通知中心
      </Link>
    </div>
  );
}

export function HealthPage() {
  const { service, health } = useServiceHealth();
  const { state, stats, lastCheck, query } = useNotificationHealth();
  const status = systemStatus(service, state, stats);
  const { query: snapshotQuery, snapshot } = useSystemSnapshot();
  const overview = useOverview();
  const space = overview.isSuccess && !overview.isPaused ? overview.data.space : null;
  const sse = useSseCoordinator();
  const [history, setHistory] = useState(false);
  const [checked, setChecked] = useState("");
  const list = useNoticeList("active", false);
  const queries = [
    health,
    query,
    snapshotQuery,
    overview,
    ...(state === "attention" || state === "unknown" ? [list] : []),
  ];
  const refreshing = queries.some((q) => q.isFetching);
  async function check() {
    setChecked("");
    const results = await Promise.all(queries.map((q) => q.refetch()));
    setChecked(
      results.some((r) => r.isError || r.isPaused)
        ? "部分本机检查未完成，请重试。"
        : "本机自检完成 · " + formatBeijingTime(new Date().toISOString()) + "，未访问外部平台。",
    );
  }
  const recorded = snapshot?.live_sessions.filter((row) => row.recording_state === "RECORDING");
  const impaired = recorded?.some((row) => row.recording_input_stalled);
  return (
    <div className="space-y-5">
      <SectionTitle title="异常与诊断" sub={"自动巡检 · " + lastCheck}>
        <Button size="compact" loading={refreshing} onClick={() => void check()}>
          <RefreshCw aria-hidden />
          本机自检
        </Button>
      </SectionTitle>
      {checked && (
        <p className="text-xs text-secondary" role="status">
          {checked}
        </p>
      )}
      {status.tone === "success" &&
      !!space &&
      space.pressure === "normal" &&
      !!recorded &&
      !impaired ? (
        <StatusMessage ok title="系统运行正常" description="当前巡检未发现待处理异常。" />
      ) : (
        state !== "attention" &&
        status.tone !== "success" && (
          <StatusMessage
            title={status.label}
            description={
              state === "unknown" ? "结果缺失或已过期，请重新检查。" : "正在核对服务和巡检记录。"
            }
          />
        )
      )}
      {(state === "attention" || state === "unknown") && <Records />}
      <SettingGroup title="巡检结果">
        <SettingRow
          title="基础服务"
          description={
            health.data?.at && service !== "error"
              ? formatBeijingTime(health.data.at, "exact")
              : undefined
          }
          value={
            <StateText
              tone={service === "ok" ? "success" : service === "degraded" ? "danger" : "neutral"}
            >
              {{ ok: "正常", degraded: "异常", error: "未知", pending: "检查中" }[service]}
            </StateText>
          }
        />
        <SettingRow
          title="直播录制"
          description={
            recorded && recorded.length > 0 ? String(recorded.length) + " 场录制中" : undefined
          }
          value={
            <StateText tone={impaired ? "warning" : recorded?.length ? "success" : "neutral"}>
              {!recorded
                ? "未核实"
                : impaired
                  ? "输入停滞"
                  : recorded.length
                    ? "录制中"
                    : "当前无录制"}
            </StateText>
          }
        />
        <SettingRow
          title="本机存储"
          description={space ? "剩余 " + formatBytes(space.free) : undefined}
          value={
            <StateText
              tone={!space ? "neutral" : space.pressure === "normal" ? "success" : "warning"}
            >
              {!space
                ? "未核实"
                : space.pressure === "normal"
                  ? "正常"
                  : space.pressure === "critical"
                    ? "空间紧急"
                    : "空间预警"}
            </StateText>
          }
        />
        <SettingRow title="实时连接" value={sseLabels[sse.status]} />
      </SettingGroup>
      <div>
        <Disclosure title="已恢复记录" open={history} onToggle={setHistory}>
          {history && <Records resolved />}
        </Disclosure>
        <Disclosure title="技术诊断" open={service === "degraded" || service === "error"}>
          {service !== "error" && health.data ? (
            <ServiceComponents items={health.data.components} health={health.data} />
          ) : (
            <ReadFailure
              name="基础服务"
              retry={() => void health.refetch()}
              retrying={health.isFetching}
            />
          )}
          {snapshot && (
            <div className="mt-2 flex flex-wrap gap-4">
              <Link className="text-accent" to="/live">
                未结束直播 {snapshot.live_sessions.length}
              </Link>
              <Link className="text-accent" to="/tasks">
                活跃任务 {snapshot.active_tasks.length}
              </Link>
            </div>
          )}
          <p className="mt-2 text-xs text-secondary">自检只读本机状态，不访问外部平台。</p>
        </Disclosure>
      </div>
    </div>
  );
}
