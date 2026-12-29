import { useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronDown, RefreshCw } from "lucide-react";
import { api, type ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { formatBeijingTime, formatBytes } from "../../lib/utils";

const names = {
  MKV: "正式录像",
  TS: "播放分片",
  FLV: "原始输入",
  MP4: "原始输入",
  MPEGTS: "原始输入",
};
const content = {
  MATCH: "音视频一致",
  MISMATCH: "音视频不一致",
  UNCHECKED: "音视频待验证",
  ARCHIVE: "正式录像",
};
const rebuild = {
  EXACT: "可逐字节重建",
  FAILED: "未能逐字节重建",
  UNCHECKED: "重建待验证",
  ARCHIVE: "保留",
};

function Summary({ preview }: { preview: ApiSchemas["LiveCleanupPreview"] }) {
  const complete = preview.candidate_bytes !== null && preview.groups.length > 0;
  const allocated =
    complete && preview.groups.every((g) => g.allocated_bytes !== null)
      ? preview.groups.reduce((total, g) => total + (g.allocated_bytes ?? 0), 0)
      : null;
  return (
    <>
      <dl className="grid grid-cols-[repeat(auto-fit,minmax(5.25rem,1fr))] gap-2 rounded-control bg-surface-muted p-3">
        {(
          [
            ["视频总占用", allocated],
            ["副本文件大小", preview.candidate_bytes],
            ["当前可释放", preview.releasable_bytes],
          ] as const
        ).map(([label, bytes]) => (
          <div key={label}>
            <dt className="text-xs text-secondary">{label}</dt>
            <dd className="mt-1 text-sm font-semibold tabular-nums sm:text-base">
              {bytes == null ? "未核实" : formatBytes(bytes)}
            </dd>
          </div>
        ))}
      </dl>
      <p className="text-xs leading-5 text-secondary">
        {complete
          ? "总占用含正式录像，按磁盘分配统计。副本大小只计算播放分片和原始输入的文件长度。"
          : "文件尚未全部核实，暂不估算整场占用。"}
        本次只读检查清单和文件信息，不解码或删除文件。
      </p>
      {!!preview.blocks.length && (
        <div className="rounded-control border border-border p-3">
          <p className="mb-1 text-sm font-medium">保留副本的原因</p>
          <ul
            aria-label="保留副本的原因"
            className="list-disc space-y-1 break-words pl-5 text-xs leading-5 text-secondary [overflow-wrap:anywhere]"
          >
            {preview.blocks.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        </div>
      )}
      {!!preview.groups.length && (
        <>
          <p className="text-sm font-medium">{complete ? "文件明细" : "已核实的部分文件"}</p>
          <p className="text-xs leading-5 text-secondary">
            音视频核验会比较每个包的内容、顺序和时间。重建核验还要逐字节匹配原文件。
            如果重建依赖原始分卷，仍须保留分卷。
          </p>
          <ul
            aria-label="按运行核对文件"
            className="max-h-64 divide-y divide-border overflow-auto focus-visible:outline-accent"
            tabIndex={0}
          >
            {preview.groups.map((g) => (
              <li
                key={String(g.run_no) + g.kind}
                className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 py-2 text-xs leading-5"
              >
                <div>
                  <p className="font-medium">
                    第 {g.run_no} 次 · {g.kind === "MPEGTS" ? "MPEG-TS" : g.kind} {names[g.kind]} ·{" "}
                    {g.count} 份
                  </p>
                  <span className="text-secondary">
                    大小 {formatBytes(g.size_bytes)} · 占用{" "}
                    {g.allocated_bytes === null ? "未核实" : formatBytes(g.allocated_bytes)}
                  </span>
                </div>
                <span className="text-secondary">
                  {g.kind === "MKV"
                    ? "保留正式录像"
                    : content[g.equivalence] + " · " + rebuild[g.reconstruction]}
                  {g.kind !== "MKV" && (
                    <span className="block text-xs font-medium text-secondary">
                      {g.kind === "TS" ? "保留分片，供转写与恢复使用" : "保留原件，供录像恢复使用"}
                    </span>
                  )}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

export function CleanupResult({ sessionId }: { sessionId: string }) {
  const query = useQuery({
    queryKey: ["live", sessionId, "cleanup-preview"],
    queryFn: async ({ signal }) => {
      const { data } = await api.GET("/live-sessions/{session_id}/cleanup-preview", {
        params: { path: { session_id: sessionId } },
        signal,
        cache: "no-store",
      });
      if (!data || data.session_id !== sessionId) throw new Error("预览场次不符");
      return data;
    },
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  return (
    <div className="space-y-3 border-t border-border pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span role="status" className="text-xs text-secondary">
          {query.isFetching
            ? "正在核对本场录制文件…"
            : query.isError
              ? "未取得本次预览"
              : query.data
                ? "核对时间 " + formatBeijingTime(query.data.checked_at) + " 北京时间"
                : ""}
        </span>
        <Button size="compact" disabled={query.isFetching} onClick={() => void query.refetch()}>
          <RefreshCw aria-hidden />
          {query.isError ? "重新核对" : "刷新预览"}
        </Button>
      </div>
      {!query.isFetching &&
        (query.isError ? (
          <p role="alert" className="text-warning">
            清理预览读取失败，请稍后重试。录制文件未变动。
          </p>
        ) : (
          query.data && <Summary preview={query.data} />
        ))}
    </div>
  );
}

export function CleanupPreview({ sessionId }: { sessionId: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <>
      <Button size="compact" aria-controls={id} aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "收起清理预览" : "查看清理预览"}
        <ChevronDown aria-hidden className={open ? "rotate-180" : ""} />
      </Button>
      <div id={id} hidden={!open}>
        {open && <CleanupResult sessionId={sessionId} />}
      </div>
    </>
  );
}
