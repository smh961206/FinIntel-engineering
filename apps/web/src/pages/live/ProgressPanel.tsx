import { useMemo, useState, type ReactNode, type RefObject } from "react";
import { Link } from "react-router-dom";
import {
  ChevronDown,
  CircleAlert,
  CircleCheck,
  CircleMinus,
  Circle,
  CircleX,
  Clock3,
  RotateCcw,
  Play,
} from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Spinner } from "../../components/ui/skeleton";
import { cn, formatBeijingTime } from "../../lib/utils";
import { knownTaskReason, liveTaskHref } from "../taskPresentation";
import { sessionTasksHref } from "./sessionTasks";
import { summaryTiming } from "./summaryState";
import { offset, playbackView, readingTarget, hasVideoAt, type PlaybackView } from "./playbackTime";
import { MediaCoverage } from "./MediaCoverage";
import {
  buildStages,
  coverageLabel,
  history,
  labels,
  output,
  position,
  primary,
  results,
  totals,
  waits,
  type Metric,
  type Numbers,
  type Session,
  type Snapshot,
  type Stage,
} from "./progressModel";

export interface Inspection {
  loading?: boolean;
  retryReport?: (() => void) | undefined;
  synced: number;
  failed: boolean;
  retry: () => void;
  playback: ApiSchemas["LivePlayback"] | undefined;
  timeline: ApiSchemas["Timeline"] | undefined;
  previousReadable: boolean;
  seek: RefObject<((ms: number) => void) | null>;
}
export interface ProgressView {
  session: string;
  expanded: Record<string, boolean>;
  scroll?: number;
  focus?: string;
  returning?: boolean;
  previousCount?: string;
}
const link =
  "font-medium text-accent underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-accent";
function Metrics({
  id,
  kind,
  values,
  keys,
  nonzero = false,
}: {
  id: string;
  kind?: string;
  values: Numbers;
  keys: readonly Metric[];
  nonzero?: boolean;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums">
      {keys.map((k) => {
        const n = values[k];
        if (!n)
          return nonzero ? null : (
            <span className="inline-flex min-h-6 items-center text-muted" key={k}>
              {labels[k]} 0 {k === "extra" || k === "executions" ? "次" : "项"}
            </span>
          );
        const unit = k === "extra" || k === "executions" ? " 次" : " 项";
        return (
          <Link
            key={k}
            data-id={k + (kind ?? "")}
            className={cn(
              link,
              "inline-flex min-h-6 items-center gap-1",
              k === "failed" && "text-danger",
              ["held", "checking", "waiting", "auth", "budget"].includes(k) && "text-warning",
              k === "completed" && "text-success",
            )}
            to={sessionTasksHref(id, { metric: k, ...(kind ? { kind } : {}) })}
          >
            {labels[k]} <b>{n}</b>
            {unit}
          </Link>
        );
      })}
    </div>
  );
}

function reason(issue: ApiSchemas["LiveStageIssue"]) {
  if (issue.state === "RECONCILING") return "外部调用结果待对账，暂停重发";
  if (issue.state === "PARTIAL_SUCCESS") return "交付结果待核对";
  return knownTaskReason(issue.reason) ?? "未恢复失败，请核对任务记录";
}
function Issues({
  row,
  id,
  playback,
  seek,
}: {
  row: Stage;
  id: string;
  playback: PlaybackView | undefined;
  seek: (ms: number) => void;
}) {
  if (!row.issues.length) return null;
  const total = row.unrecovered_failures + row.reconciling;
  return (
    <div className="space-y-1 text-xs">
      {row.issues.map((issue) => {
        const start = issue.start_ms;
        const playable =
          issue.verified_start &&
          playback &&
          start != null &&
          issue.end_ms != null &&
          issue.end_ms > start &&
          playback.resolve(start) === start &&
          hasVideoAt(playback, start);
        return (
          <div
            key={issue.task_id}
            className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-warning/20 bg-warning/5 px-3 py-2"
          >
            <div className="min-w-0 flex-1 basis-48">
              <p className="font-medium">{issue.scope ?? "范围待核对"}</p>
              <p className="mt-1 text-secondary">{reason(issue)}</p>
            </div>
            <Link className={link} data-id={issue.task_id} to={liveTaskHref(issue.task_id, id)}>
              查看任务详情
            </Link>
            {playable ? (
              <Button size="compact" onClick={() => seek(start)}>
                <Play aria-hidden />
                定位录像
              </Button>
            ) : (
              <span className="text-muted">
                {issue.verified_start ? "该处录像不可用" : "无可信定位"}
              </span>
            )}
          </div>
        );
      })}
      {row.issues.length < total && (
        <p>
          已列出 {row.issues.length} / {total} 项，点击上方异常数查看对应任务。
        </p>
      )}
    </div>
  );
}

function playableCount(
  data: Snapshot,
  inspection: Inspection | undefined,
  playback: PlaybackView | undefined,
) {
  const timeline = inspection?.timeline;
  if (
    !playback ||
    !timeline ||
    timeline.version_id !== data.timeline_version_id ||
    !data.valid_topic_keys
  )
    return null;
  const keys = new Set(data.valid_topic_keys);
  const current = timeline.entries.filter((t) => keys.has(t.entry_key));
  if (
    current.length !== data.topics ||
    new Set(current.map((t) => t.entry_key)).size !== data.topics
  )
    return null;
  return current.filter((t) => readingTarget(playback, t) !== null).length;
}

export function ProgressPanel({
  session,
  available,
  children,
  delay,
  data,
  reportIssue,
  inspection,
  view,
  update,
  seek,
}: {
  session: Session;
  available: ReactNode;
  children: ReactNode;
  delay: ReactNode;
  data: Snapshot | undefined | null;
  reportIssue: string | undefined;
  inspection: Inspection | undefined;
  view: ProgressView;
  update: (v: ProgressView) => void;
  seek: (ms: number) => void;
}) {
  const id = session.id;
  const p = session.analysis_progress ?? session.processing_media;
  const all = totals(session.stage_health ?? []);
  const rows = buildStages(session, reportIssue);
  const done = rows.filter((r) => r.badge.tone === "success").length;
  const active = rows.filter((r) => r.badge.tone === "accent").length;
  const waiting = rows.filter((r) => r.badge.waiting).length;
  const attention = rows.filter((r) => r.attention);
  // 主动选择在刷新时保持不变。新出现的异常只更新计数，避免将内容推离读者。
  const [initialOpen] = useState(() => new Set(attention.map((r) => r.kind)));
  const source = inspection?.playback?.session_id === id ? inspection.playback : undefined;
  const index = useMemo(() => source && playbackView(source), [source]);
  const playback = index?.media_gap_pending ? undefined : index;
  // 独立恢复仍保留整场缺口待核验。仅核对原声可使用已登记的回放片段，
  // 任务定位、主题统计和自动跳过缺口仍需整场核验通过。
  const restoredAudio =
    session.session_state === "CLOSED" &&
    !!session.ended_at &&
    session.platform_state === "OFFLINE" &&
    session.recording_validation_state === "PARTIAL" &&
    ["RECOVERED", "INTERRUPTED"].includes(session.recording_state) &&
    !index?.live;
  const audioIndex = restoredAudio ? index : playback;
  const playable = data ? playableCount(data, inspection, playback) : null;
  const headline = attention.length
    ? attention
        .map(
          ({ title, n, badge }) =>
            title +
            (n.held
              ? `有 ${n.held} 项待对账`
              : n.failed
                ? `有 ${n.failed} 项未恢复失败`
                : n.checking
                  ? "交付待核对"
                  : n.auth
                    ? "等待授权"
                    : n.budget
                      ? "等待预算"
                      : badge.label),
        )
        .join(" · ")
    : done === 5
      ? "本场处理完成，整场总结已发布且可读"
      : active
        ? "本场正在处理"
        : waiting
          ? "本场等待处理"
          : session.ended_at
            ? "本场处理概况"
            : "直播中";
  const expanded = (key: string, initial = false) => view.expanded[key] ?? initial;
  const historyOpen = expanded("history");
  const mediaMissing = p?.audio_gap_count ?? p?.audio_gaps?.length ?? 0;
  const needsReview =
    !!session.ended_at &&
    !!(mediaMissing || p?.transcript_gap_count || p?.correction_gap_count || p?.timeline_gap_count);
  const coverageOpen = expanded("coverage", needsReview);
  const toggle = (key: string, initial = false) =>
    update({ ...view, expanded: { ...view.expanded, [key]: !expanded(key, initial) } });
  return (
    <div className="@container space-y-3">
      {(data || available) && (
        <section className="space-y-2 rounded-xl border border-border bg-surface-muted/50 px-3.5 py-3">
          {!data ? (
            available
          ) : (
            <>
              <div role="status" aria-label="本场处理概况">
                <p className={cn("text-sm font-semibold", attention.length > 0 && "text-warning")}>
                  {headline}
                  {attention.length > 0 && active > 0 ? "，其他任务仍在处理" : ""}
                </p>
                <p className="mt-1 text-xs text-secondary">
                  已完成 {done} / 5 个阶段 · 运行 {active} · 等待 {waiting}
                  {attention.length > 0 ? " · 需关注 " + String(attention.length) : ""}
                </p>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2">
                <Metrics id={id} values={all} keys={["total", ...primary]} />
                <button
                  type="button"
                  className={cn(link, "text-xs")}
                  aria-expanded={expanded("more")}
                  onClick={() => toggle("more")}
                >
                  {expanded("more") ? "收起明细" : "任务明细"}
                </button>
              </div>
              {expanded("more") && (
                <Metrics id={id} values={all} keys={[...waits, "cancelled", "checking"]} />
              )}
            </>
          )}
        </section>
      )}
      {!data && delay && (
        <p
          role="status"
          className="rounded-lg border border-warning/25 bg-warning/10 px-3 py-2 text-xs text-warning"
        >
          本场 {delay}
        </p>
      )}
      {data && (
        <div className="flex flex-wrap items-center justify-between gap-1 text-xs text-secondary">
          <span>
            {session.ended_at ? "已登记媒体时长" : "已录至"}{" "}
            {data.duration_ms ? offset(data.duration_ms) : "暂无数据"}
          </span>
          <span>
            {session.ended_at ? "按已登记媒体时长计算，覆盖率不代表质量" : "按连续核验位置计算延迟"}
          </span>
        </div>
      )}
      {!data && !available ? (
        <p className="text-sm text-secondary">本场暂无处理任务。</p>
      ) : (
        <ul
          aria-label="本场任务状态"
          className="divide-y divide-border rounded-xl border border-border"
        >
          {!data
            ? children
            : rows.map(({ kind, title, row, n, badge }, i) => {
                const warn = initialOpen.has(kind);
                const open = expanded(kind, warn);
                const from = [
                  data.asr_until_ms,
                  data.correct_until_ms,
                  data.layout_until_ms,
                  data.topics_until_ms,
                ][i];
                const until = [
                  data.asr_gap_end_ms,
                  data.correct_gap_end_ms,
                  data.layout_gap_end_ms,
                  data.topics_gap_end_ms,
                ][i];
                const Icon = badge.waiting
                  ? n.retrying
                    ? RotateCcw
                    : Clock3
                  : badge.tone === "danger"
                    ? CircleX
                    : badge.tone === "warning"
                      ? CircleAlert
                      : badge.tone === "success"
                        ? badge.label === "已恢复"
                          ? RotateCcw
                          : CircleCheck
                        : badge.label === "待下播"
                          ? Circle
                          : CircleMinus;
                const status = i < 4 ? position(session, data, i) : undefined;
                const stats = results(data, i, p, playable);
                const gaps =
                  i === 0
                    ? p?.transcript_gaps
                    : i === 1
                      ? p?.correction_gaps
                      : i === 3
                        ? p?.timeline_gaps
                        : undefined;
                return (
                  <li key={kind} className="px-3 py-2.5">
                    <button
                      data-id={kind}
                      type="button"
                      className="grid min-h-10 w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1 rounded-md text-left hover:bg-surface-muted @min-[32rem]:grid-cols-[minmax(10rem,1.1fr)_minmax(7rem,1fr)_minmax(10rem,1.3fr)_auto]"
                      aria-expanded={open}
                      aria-controls={"stage-" + String(i)}
                      onClick={() => toggle(kind, warn)}
                    >
                      <span className="flex flex-wrap items-center gap-2 text-sm font-semibold">
                        <span className="text-xs font-medium tabular-nums text-muted">
                          0{i + 1}
                        </span>
                        {title}
                        <StatusBadge tone={badge.tone} className="[&>span:first-child]:hidden">
                          {badge.tone === "accent" ? (
                            <Spinner className="size-3" />
                          ) : (
                            <Icon aria-hidden className="size-3" />
                          )}
                          {badge.label}
                        </StatusBadge>
                      </span>
                      <span className="col-start-1 text-xs text-secondary @min-[32rem]:col-start-auto">
                        {output(data, i) ??
                          (inspection?.previousReadable && badge.tone !== "success"
                            ? "旧版仍可阅读"
                            : badge.tone === "success"
                              ? "已发布，可阅读"
                              : "")}
                      </span>
                      <span className="col-start-1 text-xs tabular-nums text-secondary @min-[32rem]:col-start-auto @min-[32rem]:text-right">
                        {status?.text}
                        {status?.bps != null && (
                          <span className="mt-1 block h-1 overflow-hidden rounded-full bg-border">
                            <span
                              className="block h-full bg-accent"
                              style={{ width: String(Math.min(100, status.bps / 100)) + "%" }}
                            />
                          </span>
                        )}
                      </span>
                      <ChevronDown
                        aria-hidden
                        className={cn(
                          "col-start-2 row-start-1 size-4 text-muted @min-[32rem]:col-start-4",
                          open && "rotate-180",
                        )}
                      />
                    </button>
                    <Metrics
                      id={id}
                      kind={kind}
                      values={n}
                      keys={["running", "waiting", "failed", "held", "checking"]}
                      nonzero
                    />
                    {i === 4 && p && session.analysis_progress && (
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-secondary">
                        <span className="min-w-40 flex-1">
                          {reportIssue ?? p.summary_message} {summaryTiming(p)}
                        </span>
                        {p.task_id && (
                          <Link className={link} data-id="summary" to={liveTaskHref(p.task_id, id)}>
                            查看当前处理任务
                          </Link>
                        )}
                      </div>
                    )}
                    <div
                      id={"stage-" + String(i)}
                      hidden={!open}
                      className="mt-2 space-y-2 rounded-lg bg-surface-muted/60 p-3 text-xs"
                    >
                      {row && (
                        <Metrics
                          id={id}
                          kind={kind}
                          values={n}
                          keys={["total", "completed", "cancelled", ...waits, ...history]}
                          nonzero
                        />
                      )}
                      {stats.length > 0 && (
                        <dl className="grid grid-cols-1 gap-x-5 gap-y-1.5 @min-[28rem]:grid-cols-2">
                          {stats.map(([label, value]) => (
                            <div key={label} className="flex flex-wrap justify-between gap-1">
                              <dt className="text-secondary">{label}</dt>
                              <dd className="font-medium tabular-nums">{value}</dd>
                            </div>
                          ))}
                        </dl>
                      )}
                      {from != null && until != null && until > from && (
                        <p className="text-warning">
                          首个待核验区间 {offset(from, true)}–{offset(until, true)}
                        </p>
                      )}

                      {!!gaps?.length && (
                        <p>
                          {["转写缺口", "校对缺口", "", "无主题引用"][i]} ·{" "}
                          {gaps
                            .map((g) => offset(g.start_ms, true) + "–" + offset(g.end_ms, true))
                            .join("、")}
                        </p>
                      )}
                      {i === 1 && (
                        <p className="text-muted">
                          零采纳也可完成校对。进入任务详情可对照原文与修改。
                        </p>
                      )}
                      {i === 2 && (
                        <p className="text-muted">仅统计正式排版。资料不全时显示已核验断点。</p>
                      )}
                      {i === 3 && <p className="text-muted">引用覆盖只反映被主题引用的时长。</p>}
                      {row ? (
                        <>
                          <Issues row={row} id={id} playback={playback} seek={seek} />
                          <div className="flex flex-wrap justify-between gap-2">
                            <span className="text-muted">
                              最后更新 {formatBeijingTime(row.last_at)}
                            </span>
                            <Link
                              className={link}
                              data-id={"list" + kind}
                              to={sessionTasksHref(id, { kind })}
                            >
                              查看任务
                            </Link>
                          </div>
                        </>
                      ) : (
                        <p className="text-muted">
                          {badge.label === "待下播" ? "下播后生成" : "暂无任务记录"}
                        </p>
                      )}
                    </div>
                  </li>
                );
              })}
        </ul>
      )}
      {!data && available && (
        <p className="text-xs text-muted">
          已恢复表示后续任务已补齐原失败内容。待处理只统计尚未恢复的失败。待对账表示外部调用结果尚未确认，系统不会自动重发。重试只统计同一任务追加的执行次数。
        </p>
      )}
      {p &&
        (!data ? (
          <MediaCoverage progress={p} />
        ) : (
          <section
            aria-label="已登记媒体覆盖率"
            className="rounded-lg border border-border text-xs"
          >
            <button
              type="button"
              aria-expanded={coverageOpen}
              aria-controls="coverage-body"
              data-id="coverage"
              onClick={() => toggle("coverage", needsReview)}
              className="flex min-h-10 w-full flex-wrap items-center justify-between gap-2 rounded-lg px-3 py-2 text-left hover:bg-surface-muted"
            >
              <span className="inline-flex items-center gap-1 font-medium">
                媒体覆盖与缺口
                <ChevronDown
                  aria-hidden
                  className={cn("size-4 text-secondary", coverageOpen && "rotate-180")}
                />
              </span>
              <span className="flex flex-wrap gap-x-3 gap-y-1 tabular-nums text-secondary">
                <span>音频覆盖 {coverageLabel(p.audio_bps)}</span>
                {!!p.empty_asr_ms && <span>识别无文字 {offset(p.empty_asr_ms, true)}</span>}
                {!!mediaMissing && (
                  <span className="text-warning">未登记音频 {mediaMissing} 处</span>
                )}
                {needsReview && !mediaMissing && (
                  <span className="text-warning">存在未覆盖区间</span>
                )}
              </span>
            </button>
            <div hidden={!coverageOpen} id="coverage-body">
              {coverageOpen && (
                <MediaCoverage progress={p} jump={{ playback: audioIndex, seek }} compact />
              )}
            </div>
          </section>
        ))}
      {data && (
        <div className="rounded-lg border border-border text-xs">
          <button
            type="button"
            aria-expanded={historyOpen}
            onClick={(event) => {
              const historyPanel = event.currentTarget.parentElement;
              toggle("history");
              if (!historyOpen) {
                requestAnimationFrame(() => historyPanel?.scrollIntoView({ block: "nearest" }));
              }
            }}
            className="flex min-h-10 w-full flex-wrap items-center justify-between gap-2 rounded-lg px-3 py-2 text-left hover:bg-surface-muted"
          >
            <span className="inline-flex items-center gap-1 font-medium">
              历史记录
              <ChevronDown
                aria-hidden
                className={cn("size-4 text-secondary", historyOpen && "rotate-180")}
              />
            </span>
            {!historyOpen && (
              <span className="flex flex-wrap gap-x-3 gap-y-1 tabular-nums text-secondary">
                <span>累计执行 {all.executions} 次</span>
                {all.extra > 0 && <span>追加重试 {all.extra} 次</span>}
                {all.restored > 0 && <span>已恢复 {all.restored} 项</span>}
                {all.replaced > 0 && <span>已替代 {all.replaced} 项</span>}
              </span>
            )}
          </button>
          {historyOpen && (
            <section
              aria-label="本场执行历史"
              className="mx-3 grid gap-3 border-t border-border py-3 @min-[36rem]:grid-cols-[2fr_3fr]"
            >
              <div className="space-y-1">
                <Metrics id={id} values={all} keys={["executions", "extra"]} />
                <p className="leading-5 text-secondary">
                  累计执行包含重试。点击次数可查看对应任务，每项只列一次。
                </p>
              </div>
              <div className="space-y-1">
                <Metrics id={id} values={all} keys={["failures", "restored", "replaced"]} />
                <p className="leading-5 text-secondary">
                  历史失败包含已恢复任务。已恢复和已替代的旧任务不计入当前任务。
                </p>
              </div>
            </section>
          )}
        </div>
      )}
    </div>
  );
}
