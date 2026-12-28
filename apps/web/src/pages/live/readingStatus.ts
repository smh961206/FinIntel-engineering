import { readableSummary } from "./digestText";
import type { ApiSchemas } from "../../api/client";
import type { StatusTone } from "../../components/ui/badge";
import { canReadSummary, type PanelName } from "./sessionPresentation";
import { stageFailed, stageName } from "./stageStatus";
import { taskTitle } from "../taskPresentation";
import { summaryBadge, summaryPublished, summaryReadIssue } from "./summaryState";

type Session = ApiSchemas["LiveSession"];
type Stage = ApiSchemas["LiveReadingStage"];
type Health = ApiSchemas["LiveStageHealth"];

const kinds = {
  逐字稿: ["live_segment.asr", "live_segment.correct", "transcript.reading_layout"],
  时间轴: ["live.topics"],
  总结: ["live.summary"],
};

const priority: Stage["state"][] = [
  "RECONCILING",
  "FAILED",
  "RUNNING",
  "PENDING",
  "RECOVERED",
  "SUCCESS",
  "CANCELLED",
];

function current(stages: Stage[], panel: PanelName) {
  const rows = stages.filter((row) => kinds[panel].includes(row.kind));
  return priority.map((state) => rows.find((row) => row.state === state)).find(Boolean);
}

function healthStage(row: Health): Stage {
  const { kind } = row;
  if (row.reconciling) return { kind, state: "RECONCILING" };
  if (stageFailed(row) || row.state === "PARTIAL_SUCCESS") return { kind, state: "FAILED" };
  if (row.running) return { kind, state: "RUNNING" };
  if (row.pending) return { kind, state: "PENDING" };
  if (row.failures) return { kind, state: "RECOVERED" };
  return { kind, state: row.state === "CANCELLED" ? "CANCELLED" : "SUCCESS" };
}

export type ReadingStatus = {
  label: string;
  tone: StatusTone;
  detail: string;
  kind?: string;
  taskState?: Stage["state"];
  spinning?: boolean;
  waiting?: boolean;
  recovered?: boolean;
  needsCheck?: boolean;
};

const tones = {
  accent: "text-accent",
  neutral: "text-secondary",
  success: "text-secondary",
  danger: "text-danger",
  warning: "text-warning",
};

export function statusColor(status: Pick<ReadingStatus, "tone" | "spinning">) {
  return status.tone === "accent" && !status.spinning ? "text-warning" : tones[status.tone];
}

const actions: Record<string, string> = {
  "live_segment.asr": "转写音频",
  "live_segment.correct": "校对文字",
  "transcript.reading_layout": "整理段落",
  "live.topics": "整理主题",
  "live.summary": "生成总结",
};

function taskStatus(row: Stage, title: string): ReadingStatus {
  const { kind, state } = row;
  const [label, tone] = (
    {
      RECONCILING: ["待对账", "warning"],
      FAILED: ["失败", "danger"],
      RUNNING: ["处理中", "accent"],
      PENDING: ["等待处理", "accent"],
      RECOVERED: ["已恢复", "success"],
      SUCCESS: ["已处理", "success"],
      CANCELLED: ["已取消", "neutral"],
    } as const
  )[state];
  const action = actions[kind];
  const detail =
    action && state === "RUNNING"
      ? "正在" + action
      : action && state === "PENDING"
        ? "等待" + action
        : title + label;
  return {
    label,
    tone,
    detail,
    kind,
    taskState: state,
    spinning: state === "RUNNING",
    recovered: state === "RECOVERED",
  };
}

const empty: ReadingStatus = { label: "暂无", tone: "neutral", detail: "暂无内容" };
const checking: ReadingStatus = { label: "待核对", tone: "warning", detail: "交付结果待核对" };

export function listStatus(session: Session, panel: PanelName): ReadingStatus {
  const rows = session.reading_stages ?? [];
  const row = current(rows, panel);
  if (!row) {
    if (panel === "总结" && !canReadSummary(session) && session.session_state === "ACTIVE")
      return { label: "待下播", tone: "neutral", detail: "下播后生成" };
    return { ...empty, detail: "暂无任务记录" };
  }
  const status = taskStatus(row, taskTitle(row.kind));
  if (status.tone !== "success") return status;
  if (panel === "总结") {
    if (!row.has_report)
      return {
        ...checking,
        tone: "neutral",
        needsCheck: true,
        detail: "任务已处理，尚未确认整场总结版本",
      };
    return {
      ...status,
      label: row.state === "RECOVERED" ? "已恢复" : "有报告",
      detail: "已有报告版本，进入详情核对正文",
    };
  }
  if (
    panel === "逐字稿" &&
    !rows.some(
      (item) =>
        item.kind === "live_segment.correct" && ["SUCCESS", "RECOVERED"].includes(item.state),
    )
  )
    return { ...empty, needsCheck: true, label: "待核对", detail: "暂未确认校对稿" };
  return status;
}

// 内容是否可读和后台是否还在工作是两个独立事实。先保留明确的异常，再解释已有正文。
export function panelStatus(
  session: Session,
  panel: PanelName,
  input: {
    readable: boolean;
    failed: boolean;
    loading: boolean;
    incomplete?: boolean;
    report?: ApiSchemas["LiveTranscriptSummary"] | undefined;
  },
): ReadingStatus {
  if (input.failed) return { label: "读取失败", tone: "warning", detail: "读取失败，请在本页重试" };
  if (input.loading) return { label: "读取中", tone: "accent", detail: "正在读取", spinning: true };
  const stages = session.stage_health ?? [];
  const rows = stages.map(healthStage);
  for (const group of session.task_groups ?? []) {
    if (!stages.some((item) => item.kind === group.kind))
      rows.push({
        kind: group.kind,
        state: group.state === "PARTIAL_SUCCESS" ? "FAILED" : group.state,
      });
  }
  const row = current(rows, panel);
  const health = stages.find((item) => item.kind === row?.kind);
  const task = row && taskStatus(row, health ? stageName(health) : taskTitle(row.kind));
  if (task?.tone === "warning" || task?.tone === "danger") return task;
  if (panel === "总结") {
    const progress = session.analysis_progress;
    const report = input.report;
    if (
      report &&
      (report.content_id !== session.content_id ||
        report.session_id !== session.id ||
        report.simulated)
    )
      return { ...checking, detail: report.simulated ? "模拟总结" : "总结与当前场次不匹配" };
    if (progress && summaryPublished(progress)) {
      const issue = summaryReadIssue(session, report ?? null, false);
      if (issue) return { ...checking, detail: issue, kind: "live.summary" };
    } else if (progress && progress.summary_state !== "NONE") {
      const badge = summaryBadge(progress);
      return {
        ...badge,
        detail: progress.summary_message || badge.label,
        spinning: progress.summary_state === "PROCESSING",
        kind: "live.summary",
      };
    }
    if (task?.tone === "accent") return task;
    if (!progress || !summaryPublished(progress))
      return report && readableSummary(report)
        ? { label: "可阅读", tone: "neutral", detail: "已读取正文，发布状态待核对" }
        : empty;
  }
  if (task && (task.tone === "accent" || row.state === "CANCELLED")) return task;
  // 原稿只证明已转写。没有活动任务时，不把缺少校对版本当作异常或推断任务正在运行。
  if (input.incomplete)
    return {
      ...empty,
      label: "待校对",
      detail: input.readable ? "仅显示已校对的内容" : "已转写，尚未校对",
    };
  if (!input.readable) return empty;
  if (task?.recovered) return task;
  return panel === "总结"
    ? { label: "已完成", tone: "success", detail: "整场总结已发布，可阅读" }
    : { label: "可阅读", tone: "success", detail: panel + "已有可读内容" };
}
