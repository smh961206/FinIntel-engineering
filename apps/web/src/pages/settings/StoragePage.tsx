import { DatabaseBackup, RefreshCw } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import type { ApiSchemas } from "../../api/client";
import { SettingRow, SectionTitle, SettingGroup, Disclosure } from "./SettingsUi";
import { ReadFailure } from "../../components/ReadFailure";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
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

function Backups({ data, target }: { data: ApiSchemas["SystemOverview"]; target: boolean }) {
  const { limits } = data;
  const verified = verifiedBackup(data);
  const [open, setOpen] = useState(target);
  return (
    <div>
      <SettingGroup title="备份">
        <div>
          <SettingRow
            icon={DatabaseBackup}
            title={verified ? "本机数据库" : "最近成功备份"}
            description={
              <>
                {data.last_backup_at ? formatBeijingTime(data.last_backup_at) : "暂无成功记录"}
                {verified &&
                  (data.backup?.automatic ? " 自动备份 · " : " 手动备份 · ") +
                    formatBeijingTime(verified) +
                    " 隔离恢复验证通过"}
                {data.backup?.state === "failed" && (
                  <span className="text-danger"> · 最近一次备份失败</span>
                )}
                {data.restore?.state === "failed" && (
                  <span className="text-danger"> · 最近一次恢复失败</span>
                )}
              </>
            }
            action={
              <Button size="compact" aria-expanded={open} onClick={() => setOpen(!open)}>
                {open ? "收起" : "查看详情"}
              </Button>
            }
          />
          {open && (
            <div className="mx-3 mb-3 divide-y divide-border rounded-lg bg-surface-muted/60">
              <Run title="最近备份任务" record={data.backup} />
              <Run title="最近恢复任务" record={data.restore} />
              <div className="px-4">
                <Disclosure title="备份规则与目标">
                  <div className="space-y-2 text-xs leading-5 text-secondary">
                    <p>
                      计划保留 {limits.daily_keep} 份日备份、{limits.weekly_keep} 份周备份，
                      {limits.include_av ? "包含" : "不包含"}音视频。
                    </p>
                    <p>
                      目标为最多丢失 {limits.rpo_hours_target} 小时的数据，并在{" "}
                      {limits.rto_hours_target} 小时内恢复。
                    </p>
                    <p>
                      {data.backup?.automatic ? "每日空闲时备份，录制中顺延。" : "自动执行待核验。"}
                    </p>
                  </div>
                </Disclosure>
              </div>
            </div>
          )}
        </div>
      </SettingGroup>
      <p className="mt-2 text-xs leading-5 text-secondary">
        {verified
          ? data.backup?.off_device_verified
            ? "异盘副本已回读校验，不含音视频。"
            : "副本与原数据在同一磁盘，不含音视频。磁盘损坏时可能一起丢失。"
          : "恢复验证尚无独立核验记录。仅凭任务完成，无法确认备份可用。"}
      </p>
    </div>
  );
}

function Disk({ data }: { data: ApiSchemas["SystemOverview"] }) {
  const [open, setOpen] = useState(false);
  const { space, media, limits } = data;
  return (
    <div className="surface-panel divide-y divide-border">
      <div className="space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-[15px] font-semibold">录制盘</h3>
          {space && (
            <span className="text-xs text-secondary">总容量 {formatBytes(space.total)}</span>
          )}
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
              <time>核验于 {formatBeijingTime(data.checked_at)}</time>
            </div>
          </div>
        ) : (
          <p role="status" className="text-sm text-warning">
            无法核实录制盘空间，请检查媒体目录挂载后刷新。
          </p>
        )}
      </div>

      <div>
        {media && (
          <div className="flex flex-wrap gap-x-4 gap-y-1 px-4 pt-3 text-xs text-secondary">
            <span>
              已登记媒体{" "}
              <strong className="font-medium text-ink">{formatBytes(media.total)}</strong>
            </span>
            {Object.entries(categories).map(([key, label]) => (
              <span key={key}>
                {label} {formatBytes(media[key as keyof typeof categories])}
              </span>
            ))}
          </div>
        )}
        <SettingRow
          title="保留规则"
          description={
            <>
              音视频保留 {limits.retention_days} 天，图片
              {limits.keep_images ? "长期保留" : "未设永久保留"}，文字
              {limits.keep_text ? "长期保留" : "未设永久保留"}。
            </>
          }
          action={
            <Button
              size="compact"
              aria-expanded={open}
              aria-controls="settings-preview"
              onClick={() => setOpen(!open)}
            >
              {open ? "收起预览" : "清理预览"}
            </Button>
          }
        />
        <div
          id="settings-preview"
          hidden={!open}
          className="mx-3 mb-3 space-y-3 rounded-lg bg-surface-muted/60 p-3 text-xs leading-5 text-secondary"
        >
          <p>按场次核对冗余文件和保护原因。预览不会删除文件。</p>
          {media && (
            <p>
              同一文件只统计一次。其中 {formatBytes(media.held)}{" "}
              已固定、长期保留或被任务占用。其余文件仍需逐场核对。
            </p>
          )}
          <p>
            转写临时音频保留 {limits.asr_temp_hours} 小时。在途任务保护
            {limits.protect_pending ? "已开启" : "未开启"}。
          </p>
          {open && <SessionLookup />}
        </div>
      </div>
    </div>
  );
}

export function StoragePage() {
  const [params] = useSearchParams();
  const target = params.get("tab") === "backups";
  const overview = useOverview(true);
  // 大文件统计单独失败时仍能核对备份，正常情况只请求一次概况。
  const backup = useOverview(false, overview.isError || overview.isPaused);
  return (
    <div className="space-y-5">
      <SectionTitle title="存储与备份">
        <Button
          size="compact"
          loading={overview.isFetching}
          onClick={() => void overview.refetch()}
        >
          <RefreshCw aria-hidden />
          刷新
        </Button>
      </SectionTitle>
      {overview.isError || overview.isPaused ? (
        <>
          <ReadFailure
            name="存储空间"
            retry={() => void overview.refetch()}
            retrying={overview.isFetching}
          />
          {backup.isSuccess && !backup.isPaused ? (
            <Backups key={String(target)} data={backup.data} target={target} />
          ) : backup.isError || backup.isPaused ? (
            <ReadFailure
              name="备份记录"
              retry={() => void backup.refetch()}
              retrying={backup.isFetching}
            />
          ) : null}
        </>
      ) : !overview.data ? (
        <p role="status" className="text-sm text-secondary">
          正在读取本机记录…
        </p>
      ) : (
        <>
          <Disk data={overview.data} />
          <Backups key={String(target)} data={overview.data} target={target} />
        </>
      )}
    </div>
  );
}
