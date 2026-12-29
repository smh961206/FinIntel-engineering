import { Archive, ChevronDown, HardDrive, RefreshCw } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import type { ApiSchemas } from "../../api/client";
import { PanelHeading } from "../../components/PanelHeader";
import { ReadFailure } from "../../components/ReadFailure";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { ContentTab, ContentTabs } from "../../components/ui/content-tabs";
import { formatBeijingTime, formatBytes } from "../../lib/utils";
import { SessionLookup } from "./SessionLookup";
import { useOverview, verifiedBackup } from "./systemQueries";

const runLabels = {
  pending: "等待中",
  running: "进行中",
  succeeded: "成功",
  failed: "失败",
  cancelled: "已取消",
  unknown: "状态未知",
};
const categories = { video: "视频", audio: "音频", image: "图片", other: "其他文件" } as const;

function Run({ title, record }: { title: string; record: ApiSchemas["MaintenanceRecord"] | null }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-4">
      <h3 className="text-sm font-medium">{title}</h3>
      {record ? (
        <div className="flex flex-wrap items-center gap-2 text-xs text-secondary">
          <span>
            {record.finished_at ? "完成于 " : "开始于 "}
            {formatBeijingTime(record.finished_at ?? record.created_at)}
          </span>
          <StatusBadge
            tone={
              record.state === "failed"
                ? "danger"
                : record.state === "succeeded"
                  ? "success"
                  : "neutral"
            }
          >
            {runLabels[record.state]}
          </StatusBadge>
        </div>
      ) : (
        <span className="text-sm text-secondary">暂无记录</span>
      )}
    </div>
  );
}

function Backups({ data }: { data: ApiSchemas["SystemOverview"] }) {
  const { limits } = data;
  const verified = verifiedBackup(data);
  return (
    <section className="surface-panel divide-y divide-border">
      <div className="space-y-2 p-4">
        <PanelHeading icon={Archive}>最近成功备份</PanelHeading>
        <p className="text-lg font-semibold tabular-nums">
          {data.last_backup_at ? formatBeijingTime(data.last_backup_at) : "暂无成功记录"}
        </p>
      </div>
      <Run title="最近备份任务" record={data.backup} />
      <Run title="最近恢复任务" record={data.restore} />
      <details className="px-4 text-sm">
        <summary className="min-h-11 cursor-pointer py-3 font-medium">备份规则与目标</summary>
        <div className="space-y-2 pb-4 text-secondary">
          <p>
            保留 {limits.daily_keep} 份日备份、{limits.weekly_keep} 份周备份，
            {limits.include_av ? "包含" : "不包含"}音视频。
          </p>
          <p>
            目标为最多丢失 {limits.rpo_hours_target} 小时的数据，并在 {limits.rto_hours_target}{" "}
            小时内恢复。
          </p>
          <p className="text-xs">仅显示本机配置，自动执行和异盘存放情况待核验。</p>
        </div>
      </details>
      <div className="px-4 py-3 text-xs leading-5 text-secondary">
        {verified ? (
          <p>
            本机数据库备份已于 {formatBeijingTime(verified)}{" "}
            在隔离库恢复验证。副本与原数据在同一磁盘，不含音视频。
          </p>
        ) : (
          "恢复验证尚无独立核验记录。仅凭任务完成，无法确认备份可用。"
        )}
      </div>
    </section>
  );
}

function Disk({ data }: { data: ApiSchemas["SystemOverview"] }) {
  const [open, setOpen] = useState(false);
  const { space, media, limits } = data;
  return (
    <>
      <section className="surface-panel divide-y divide-border">
        <div className="space-y-3 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <PanelHeading icon={HardDrive}>录制盘</PanelHeading>
            <time className="text-xs text-muted">核验于 {formatBeijingTime(data.checked_at)}</time>
          </div>
          {space ? (
            <div className="space-y-2">
              <div className="flex flex-wrap items-baseline gap-2 text-sm text-secondary">
                <strong className="text-2xl font-semibold text-ink tabular-nums">
                  {formatBytes(space.free)}
                </strong>
                可用
                {space.pressure !== "normal" && (
                  <StatusBadge tone={space.pressure === "critical" ? "danger" : "warning"}>
                    {space.pressure === "critical" ? "空间紧急" : "空间预警"}
                  </StatusBadge>
                )}
              </div>
              <div
                className="h-2 overflow-hidden rounded-full bg-surface-muted"
                role="meter"
                aria-label="磁盘使用量"
                aria-valuemin={0}
                aria-valuemax={space.total}
                aria-valuenow={space.used}
                aria-valuetext={formatBytes(space.used)}
              >
                <div
                  className={
                    "h-full rounded-full " +
                    (space.pressure === "normal"
                      ? "bg-accent"
                      : space.pressure === "critical"
                        ? "bg-danger"
                        : "bg-warning")
                  }
                  style={{ width: String((space.used / space.total) * 100) + "%" }}
                />
              </div>
              <div className="flex flex-wrap justify-between gap-2 text-xs text-secondary tabular-nums">
                <span>已用 {formatBytes(space.used)}</span>
                <span>总容量 {formatBytes(space.total)}</span>
              </div>
            </div>
          ) : (
            <p role="status" className="text-sm text-warning">
              无法核实录制盘空间，请检查媒体目录挂载后刷新。
            </p>
          )}
        </div>
        {media && (
          <div className="space-y-3 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 text-sm font-medium">
              <h3>已登记媒体</h3>
              {formatBytes(media.total)}
            </div>
            <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
              {Object.entries(categories).map(([key, title]) => (
                <div key={key} className="space-y-1">
                  <dt className="text-xs text-secondary">{title}</dt>
                  <dd className="font-medium tabular-nums">
                    {formatBytes(media[key as keyof typeof categories])}
                  </dd>
                </div>
              ))}
            </dl>
            <p className="text-xs leading-5 text-secondary">
              同一文件只统计一次。其中 {formatBytes(media.held)}{" "}
              已固定、长期保留或被任务占用。其余文件仍需逐场核对。
            </p>
          </div>
        )}
        <details className="px-4 text-sm">
          <summary className="min-h-11 cursor-pointer py-3 font-medium">保留规则</summary>
          <div className="space-y-2 pb-4 text-secondary">
            <p>
              音视频保留 {limits.retention_days} 天，转写临时音频保留 {limits.asr_temp_hours} 小时。
            </p>
            <p>
              图片{limits.keep_images ? "永久保留" : "未设永久保留"}，文字
              {limits.keep_text ? "永久保留" : "未设永久保留"}，在途任务保护
              {limits.protect_pending ? "已开启" : "未开启"}。
            </p>
            <p className="text-xs">仅显示本机配置。实际可清理范围以逐场预览为准。</p>
          </div>
        </details>
      </section>
      <section className="surface-panel px-4 text-sm">
        <button
          type="button"
          className="flex min-h-11 w-full flex-wrap items-center gap-2 py-3 font-medium"
          aria-expanded={open}
          aria-controls="settings-preview"
          onClick={() => setOpen(!open)}
        >
          清理预览<span className="ml-auto text-xs font-normal text-secondary">按场次核对</span>
          <ChevronDown className={"size-4 text-muted " + (open ? "rotate-180" : "")} aria-hidden />
        </button>
        <div id="settings-preview" hidden={!open} className="space-y-3 border-t border-border py-4">
          <p className="text-xs leading-5 text-secondary">
            查看预计可释放的冗余文件和保护原因。预览不会删除文件。
          </p>
          {open && <SessionLookup />}
        </div>
      </section>
    </>
  );
}

export function StoragePage() {
  const [params, setParams] = useSearchParams();
  const backups = params.get("tab") === "backups";
  const overview = useOverview(!backups);
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <ContentTabs aria-label="存储与备份">
          <ContentTab
            className="pointer-coarse:min-h-11"
            active={!backups}
            onClick={() => setParams({}, { replace: true })}
          >
            存储空间
          </ContentTab>
          <ContentTab
            className="pointer-coarse:min-h-11"
            active={backups}
            onClick={() => setParams({ tab: "backups" }, { replace: true })}
          >
            备份与恢复
          </ContentTab>
        </ContentTabs>
        <Button
          size="compact"
          disabled={overview.isFetching}
          loading={overview.isFetching}
          onClick={() => void overview.refetch()}
        >
          <RefreshCw aria-hidden />
          刷新
        </Button>
      </div>
      {overview.isError || overview.isPaused ? (
        <ReadFailure
          name={backups ? "备份记录" : "存储空间"}
          retry={() => void overview.refetch()}
          retrying={overview.isFetching}
        />
      ) : !overview.data ? (
        <p role="status" className="text-sm text-secondary">
          正在读取本机记录…
        </p>
      ) : backups ? (
        <Backups data={overview.data} />
      ) : (
        <Disk data={overview.data} />
      )}
    </div>
  );
}
