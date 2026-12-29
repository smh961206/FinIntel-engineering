import { useQuery } from "@tanstack/react-query";
import { CircleAlert, CircleCheck, KeyRound, RefreshCw, Settings2 } from "lucide-react";
import { useEffect, useRef } from "react";
import { Link, useLocation } from "react-router-dom";

import { queryKeys } from "../../api/queryKeys";
import { getHealth, type Snapshot } from "../../api/session";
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
        <p className="text-xs leading-5 text-secondary">{item.detail}</p>
        {item.status !== "已生效" && <p className="text-xs text-muted">{impact[item.target]}</p>}
      </div>
      {item.unavailable ? (
        <span className="text-xs text-muted" tabIndex={-1} data-config-target={item.target}>
          目录或凭据状态不完整，请重新核对
        </span>
      ) : (
        <Button
          asChild
          size="compact"
          variant={item.status === "未配置" ? "primary" : "secondary"}
          className="pointer-coarse:min-h-11"
        >
          <Link
            to={"/settings/providers?service=" + item.target}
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

function SystemEvidence({ items }: { items: ReadinessItem[] }) {
  // 只观察全局快照。早期服务没有磁盘或备份核验结果，零字节的占位不能视为实测。
  const snapshot = useQuery<Snapshot>({ queryKey: queryKeys.snapshot, enabled: false });
  const storage = snapshot.isSuccess && !snapshot.isPaused ? snapshot.data.storage : undefined;
  const changes = items
    .filter((row): row is ReadinessItem & { publishedAt: string } => !!row.publishedAt)
    .sort((a, b) => Date.parse(b.publishedAt) - Date.parse(a.publishedAt));
  return (
    <details className="surface-panel px-4 text-sm">
      <summary className="cursor-pointer py-3 font-medium">空间、备份与最近发布</summary>
      <div className="space-y-2 border-t border-border py-3 text-xs leading-5 text-secondary">
        <p>
          {storage && storage.total_bytes > 0
            ? "可用空间 " +
              formatBytes(storage.free_bytes) +
              " / " +
              formatBytes(storage.total_bytes)
            : "存储空间未核实"}{" "}
          · 暂无备份与恢复验证记录
        </p>
        {changes.length ? (
          changes.map((item) => (
            <div key={item.target} className="flex flex-wrap justify-between gap-x-3">
              <span>{item.title}</span>
              <time className="tabular-nums">{formatBeijingTime(item.publishedAt)}</time>
            </div>
          ))
        ) : (
          <p>暂无可核对的发布时间。</p>
        )}
      </div>
    </details>
  );
}

export function ConfigStatusPage() {
  const health = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
    enabled: false,
  });
  const available = health.isSuccess && !health.isPaused && health.data.status === "ok";
  const { label, items, data, loading, retry, retrying } = useReadiness(available);
  const ready = label === "配置已生效";
  const ordered = [...items].sort((a, b) => readinessOrder[a.status] - readinessOrder[b.status]);
  const active = ordered.filter((item) => item.status === "已生效");
  const attention = ordered.filter((item) => item.status !== "已生效");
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
    list.current?.querySelector<HTMLElement>('[data-config-target="' + row.target + '"]')?.focus();
  }, [items, returned]);
  if (loading || (health.isPending && !health.isPaused))
    return <PanelLoading label="读取配置状态" />;
  if (!available)
    return (
      <ReadFailure
        name="本机服务"
        message="本机服务未就绪，暂时无法判断配置状态。"
        retry={() => void health.refetch()}
        retrying={health.isFetching}
      />
    );
  if (!items.length)
    return (
      <ReadFailure
        name="配置状态"
        message="配置状态未知，请重新核对。"
        retry={retry}
        retrying={retrying}
      />
    );
  return (
    <div ref={list} className="@container space-y-4">
      <section className="surface-panel px-4 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <PanelHeading icon={ready ? CircleCheck : CircleAlert}>配置状态</PanelHeading>
          <StatusBadge tone={ready ? "success" : label === "配置异常" ? "danger" : "warning"}>
            {label}
          </StatusBadge>
          <Button
            size="compact"
            className="ml-auto"
            onClick={retry}
            loading={retrying}
            disabled={retrying}
          >
            <RefreshCw aria-hidden />
            重新核对
          </Button>
        </div>
        <p className="mt-3 text-base font-semibold">
          {attention.length ? String(attention.length) + " 项需关注，" : ""}
          {active.length} 项已生效
        </p>
        <p className="mt-1 text-xs leading-5 text-secondary">
          录制和已有内容仍可使用。
          {items.some((item) => item.status === "未配置") &&
            "缺少密钥的直播转写、分析和财经查询会等待配置。"}
          后台加载以共享版本记录为准，尚未逐个核验工作进程。实际调用另需授权。
        </p>
        {data?.as_of && (
          <p className="mt-2 text-xs text-muted">
            服务快照 {formatBeijingTime(data.as_of)} · 调用策略 V{data.published.revision}
          </p>
        )}
      </section>
      {attention.length > 0 && (
        <section aria-label="需关注的配置" className="surface-panel divide-y divide-border">
          {attention.map((item) => (
            <StatusRow key={item.target} item={item} />
          ))}
        </section>
      )}
      {active.length > 0 && (
        <section aria-label="已生效的配置" className="surface-panel divide-y divide-border">
          {active.map((item) => (
            <StatusRow key={item.target} item={item} />
          ))}
        </section>
      )}
      <SystemEvidence items={items} />
    </div>
  );
}
