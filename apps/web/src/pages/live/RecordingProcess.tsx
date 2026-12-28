import { Activity, Clock3, Files, Radio, Video } from "lucide-react";
import { useState } from "react";
import { PanelHeading } from "../../components/PanelHeader";
import { cn, formatBeijingTime } from "../../lib/utils";
import { CleanupPreview } from "./CleanupPreview";
import type { processData } from "./recordingProcessData";

type Data = ReturnType<typeof processData>;

export function ProcessTimeline({
  data,
  run,
  duration,
  impact,
  result,
  warning,
  children,
}: {
  children: React.ReactNode;
  data: Data;
  run: string;
  duration: string;
  impact: string;
  result: string;
  warning: boolean;
}) {
  const [issues, setIssues] = useState(false);
  const items = data.timeline.filter((e) => !issues || e.warning || e.extra || e.recovery);
  const date = formatBeijingTime(data.timeline[0]?.at ?? data.detected).slice(0, 10);
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="flex items-center gap-2 font-semibold">
            <Activity aria-hidden className="size-4 text-accent" />
            {data.status}
          </h3>
          {(data.health.warning || data.receiving) && (
            <p
              role="status"
              aria-label="录制健康"
              className={cn(
                "mt-1 text-xs",
                data.health.warning ? "text-warning" : "text-secondary",
              )}
            >
              {data.health.label}
            </p>
          )}
          {duration && <p className="mt-1 text-xs text-secondary">{duration}</p>}
        </div>
        <p className={cn("text-xs", warning ? "text-warning" : "text-secondary")}>{result}</p>
      </div>
      {impact && <p className="text-xs text-secondary">{impact}</p>}
      <p className="text-xs text-secondary">{data.replay}</p>
      {children}
      {data.noRun && <p className="text-secondary">{data.noRun}</p>}
      {data.recent && (
        <p className="rounded-md bg-surface-muted px-3 py-2 text-xs leading-5 wrap-anywhere">
          <span className="mr-2 font-medium">近期异常记录</span>
          {data.recent}
        </p>
      )}
      <details className="space-y-3">
        <summary className="cursor-pointer text-sm font-medium text-accent">运行与重连详情</summary>
        {run && <p className="text-xs text-secondary">{run}</p>}
        <div className="grid items-start gap-4 md:grid-cols-[minmax(0,1fr)_17rem]">
          <section className="surface-panel min-w-0 p-3 sm:p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <PanelHeading as="h3" icon={Clock3}>
                关键节点
              </PanelHeading>
              <label className="flex min-h-8 items-center gap-1.5 text-xs text-secondary">
                <input
                  type="checkbox"
                  className="accent-accent"
                  checked={issues}
                  onChange={(e) => setIssues(e.target.checked)}
                />
                只看异常与恢复
              </label>
            </div>
            <p className="mb-3 text-xs text-muted">{date} · 北京时间</p>
            <ol aria-label="录制过程时间线">
              {items.map((e) => {
                const time = formatBeijingTime(e.at);
                return (
                  <li key={e.at + e.title + e.detail} className="group flex gap-3">
                    <time
                      className="w-16 shrink-0 text-xs leading-5 text-secondary"
                      dateTime={e.at}
                      title={time}
                    >
                      {time.startsWith(date) ? time.slice(11) : time.slice(5)}
                    </time>
                    <div className="relative min-w-0 flex-1 border-l border-border pb-4 pl-4 md:grid md:grid-cols-[9rem_1fr] md:pb-5 group-last:border-transparent group-last:pb-0">
                      <span
                        aria-hidden
                        className={cn(
                          "absolute top-1.5 -left-[4.5px] size-2 rounded-full ring-4 ring-surface",
                          e.warning ? "bg-warning" : "bg-accent",
                        )}
                      />
                      <p className={cn("font-medium", e.warning && "text-warning")}>{e.title}</p>
                      <p className="mt-0.5 text-xs leading-5 wrap-anywhere text-secondary">
                        {e.detail}
                      </p>
                      {e.extra && (
                        <details className="mt-1 text-xs leading-5 wrap-anywhere md:col-span-2">
                          <summary className="cursor-pointer text-warning">
                            查看本次异常记录
                          </summary>
                          {e.extra}
                        </details>
                      )}
                    </div>
                  </li>
                );
              })}
            </ol>
            {issues && !items.length && (
              <p className="text-secondary">未找到带时间的异常或恢复节点。</p>
            )}
            {!data.runs.length && <p className="mt-3 text-xs text-muted">暂无逐次运行记录。</p>}
          </section>
          <section className="surface-panel min-w-0 p-3 sm:p-4">
            <PanelHeading as="h3" icon={Radio}>
              各环节状态
            </PanelHeading>
            <dl className="mt-1 divide-y divide-border">
              {data.stages.map(([label, value]) => (
                <div key={label} className="py-2.5 last:pb-0">
                  <dt className="text-xs text-secondary">{label}</dt>
                  <dd className="mt-1">{value}</dd>
                </div>
              ))}
            </dl>
          </section>
        </div>
      </details>
    </>
  );
}

export function RecordingFiles({ data, sessionId }: { data: Data; sessionId: string }) {
  return (
    <>
      <section className="surface-panel space-y-2 p-4">
        <PanelHeading as="h3" icon={Files}>
          {data.files.released ? "已完成副本回收" : "暂不清理"}
        </PanelHeading>
        {data.files.released ? (
          <p>已删除的副本合计 {data.files.released}，下方保留清理前登记值。</p>
        ) : (
          <p>{data.files.blocked}。自动回收未启用。</p>
        )}
        <p className="text-xs text-secondary">
          大小来自原始输入记录、分片清单和录像登记。共享引用可能重复计数，不能据此推算可释放空间。
        </p>
        {!data.files.released && <CleanupPreview key={sessionId} sessionId={sessionId} />}
      </section>
      {data.files.formats.map((f) => (
        <section key={f.title} className="surface-panel space-y-2 p-4">
          <div className="flex flex-wrap justify-between gap-2">
            <PanelHeading as="h3" icon={Video}>
              {f.title}
            </PanelHeading>
            <span className="font-semibold">{f.size}</span>
          </div>
          <p className="text-secondary">{f.note}</p>
          {!!f.rows.length && (
            <details>
              <summary className="cursor-pointer text-xs leading-6 text-accent">按运行查看</summary>
              <dl className="divide-y divide-border">
                {f.rows.map((r) => (
                  <div key={r.label} className="flex flex-wrap justify-between gap-1 py-2">
                    <dt>
                      {r.label} · {r.archive}
                    </dt>
                    <dd>{r.value}</dd>
                  </div>
                ))}
              </dl>
            </details>
          )}
        </section>
      ))}
    </>
  );
}
