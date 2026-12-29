import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type { Inspection } from "./ProgressPanel";
import { LiveProcessing } from "./LiveProcessing";
import { totals, type Stage, type Session, type Snapshot } from "./progressModel";

const data: Snapshot = {
  duration_ms: 4800000,
  audio_ms: 4800000,
  text_ms: 4760000,
  recognized: 120,
  audio_pieces: 120,
  corrected: 118,
  text_pieces: 120,
  proposals: null,
  accepted: 0,
  proposal_samples: 0,
  edit_samples: 118,
  unchanged: 118,
  layout_windows: 19,
  layout_total: 20,
  sentences: null,
  paragraphs: null,
  sentence_breaks: 16,
  paragraph_breaks: 8,
  topics: 1,
  excerpts: 0,
  latest_topic_ms: 0,
  topic_windows: 3,
  topic_waiting: 1,
  topic_failed: 0,
  asr_until_ms: 4800000,
  correct_until_ms: 4760000,
  correct_gap_end_ms: 4780000,
  layout_until_ms: 4000000,
  topics_until_ms: 3900000,
};
const at = "2026-12-20T10:00:00Z";
const counts = {
  completed: 0,
  executions: 3,
  registering: 0,
  queued: 0,
  dependency: 0,
  retrying: 0,
  auth: 0,
  budget: 0,
  other: 0,
  replaced: 0,
  cancelled: 0,
  checking: 0,
};
const issue = {
  task_id: "task",
  sequence: 1,
  state: "RECONCILING",
  reason: "PRIVATE_ERROR",
  scope: "分片 #1",
  verified_start: true,
  start_ms: 1000,
  end_ms: 2000,
};
const stage: Stage = {
  kind: "live_segment.correct",
  stage: "校对",
  pending: 0,
  running: 1,
  failures: 0,
  unrecovered_failures: 0,
  reconciling: 1,
  retries: 2,
  last_at: at,
  last_error: null,
  last_task_id: "task",
  state: "RUNNING",
  issues: [issue],
  counts,
};
const session: Session = {
  id: "abdcbabc-7360-4619-9c25-6cb25dd355f2",
  creator_id: "creator",
  content_id: "content",
  revision: 1,
  platform: "douyin",
  platform_state: "LIVE",
  session_state: "ACTIVE",
  recording_state: "RECORDING",
  ai_state: "RUNNING",
  detected_at: at,
  started_at: at,
  ended_at: null,
  recorded_ms: 4800000,
  lag_ms: null,
  processing: data,
  stage_health: [stage],
};
const inspection: Inspection = {
  synced: 1,
  failed: false,
  retry: vi.fn(),
  timeline: undefined,
  previousReadable: false,
  seek: { current: vi.fn() },
  playback: {
    session_id: session.id,
    items: [{ kind: "VIDEO", start_ms: 0, end_ms: 3000, segment_id: "video" }],
  },
};

function panel(value: Session, info = inspection, reportIssue?: string) {
  return (
    <MemoryRouter>
      <LiveProcessing defaultOpen session={value} inspection={info} reportIssue={reportIssue} />
    </MemoryRouter>
  );
}

it("处理与对账并存，只计一个运行阶段，追加执行不增加任务，定位可信录像", async () => {
  render(panel(session));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getAllByRole("listitem")).toHaveLength(5);
  expect(dialog.getByLabelText("本场处理概况")).toHaveTextContent("运行 1 · 等待 0 · 需关注 1");
  expect(dialog.getByText(/处理至 01:19:20/)).toHaveTextContent("落后 40 秒");
  expect(dialog.getByText(/首个待核验区间/)).toHaveTextContent("01:19:20–01:19:40");
  expect(dialog.getAllByRole("link", { name: /当前任务 2 项/ })).toHaveLength(2);
  expect(dialog.getByText("实际采纳").nextElementSibling).toHaveTextContent("0 处");
  expect(dialog.getByText("建议修改").nextElementSibling).toHaveTextContent("暂无数据");
  expect(dialog.queryByText(/PRIVATE_ERROR/)).toBeNull();
  await userEvent.click(dialog.getByRole("button", { name: /历史记录/ }));
  expect(dialog.getByRole("button", { name: /历史记录/ })).not.toHaveTextContent("追加重试");
  expect(dialog.getAllByRole("link", { name: /累计执行 3 次/ })[0]?.getAttribute("href")).toContain(
    "metric=executions",
  );
  await userEvent.click(dialog.getByRole("button", { name: "定位录像" }));
  expect(inspection.seek.current).toHaveBeenCalledWith(1000);
});

it("历史收起仅预览有变化的计数，展开后各项只出现一次，保留本场筛选", async () => {
  const user = userEvent.setup();
  const done = {
    ...stage,
    running: 0,
    reconciling: 0,
    retries: 0,
    issues: [],
    counts: { ...counts, completed: 374, executions: 376, replaced: 2 },
  };
  render(panel({ ...session, stage_health: [done] }));
  const dialog = within(screen.getByRole("dialog"));
  const toggle = dialog.getByRole("button", { name: /历史记录/ });
  expect(toggle).toHaveTextContent("累计执行 376 次");
  expect(toggle).toHaveTextContent("已替代 2 项");
  expect(toggle).not.toHaveTextContent("追加重试");
  expect(dialog.getByRole("link", { name: "当前任务 374 项" })).toBeVisible();
  await user.click(toggle);
  expect(toggle).toHaveTextContent(/^历史记录$/);
  const details = within(dialog.getByRole("region", { name: "本场执行历史" }));
  expect(details.getByRole("link", { name: "已替代 2 项" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=" + session.id + "&metric=replaced",
  );
  expect(details.getByRole("link", { name: "累计执行 376 次" })).toBeVisible();
  expect(details.getByText("追加重试 0 次")).toBeVisible();
  expect(details.getByText("已恢复 0 项")).toBeVisible();
  await user.keyboard("{Enter}");
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(dialog.queryByRole("region", { name: "本场执行历史" })).toBeNull();
});

it("排队不转圈，刷新带来异常不抢展开，失效录像或未知范围只保留查看任务", async () => {
  const waiting = {
    ...stage,
    pending: 1,
    running: 0,
    reconciling: 0,
    state: "QUEUED",
    counts: { ...counts, queued: 1 },
    issues: [],
  };
  const { rerender } = render(panel({ ...session, stage_health: [waiting] }));
  expect(document.querySelector('[class*="animate-spin"]')).toBeNull();
  const button = screen.getByRole("button", { name: /校对.*排队中/ });
  expect(button).toHaveAttribute("aria-expanded", "false");
  rerender(panel(session, { ...inspection, playback: { session_id: session.id, items: [] } }));
  expect(button).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(button);
  expect(screen.getByText("该处录像不可用")).toBeVisible();
  rerender(
    panel({
      ...session,
      stage_health: [{ ...stage, issues: [{ ...issue, verified_start: false }] }],
    }),
  );
  expect(screen.getByText("无可信定位")).toBeVisible();
  expect(screen.queryByRole("button", { name: "定位录像" })).toBeNull();
  expect(screen.getByRole("link", { name: "查看任务详情" })).toHaveAttribute(
    "href",
    expect.stringContaining("task"),
  );
});

it("下播区分未核验与零覆盖，保留旧稿，交付核对后才计入完成", () => {
  const ended: Session = {
    ...session,
    ended_at: at,
    session_state: "CLOSED",
    stage_health: [],
    analysis_progress: {
      summary_state: "READY",
      summary_message: "报告已发布",
      task_id: "new",
      audio_bps: 9000,
      transcript_bps: null,
      correction_bps: 8000,
      timeline_bps: 0,
    },
  };
  const { rerender } = render(
    panel(ended, { ...inspection, previousReadable: true }, "本场总结发布记录尚未同步"),
  );
  expect(screen.getByText("引用覆盖 0.00%")).toBeVisible();
  expect(screen.getByText("正文覆盖 暂无数据")).toBeVisible();
  expect(screen.getByText("旧版仍可阅读")).toBeVisible();
  expect(screen.getByLabelText("本场处理概况")).toHaveTextContent("已完成 0 / 5");
  rerender(panel(ended));
  expect(screen.getByLabelText("本场处理概况")).toHaveTextContent("已完成 1 / 5");
});
it("直播进度共用任务错误短句，未登记原因不回显", async () => {
  const failed = {
    ...stage,
    unrecovered_failures: 2,
    reconciling: 0,
    issues: [
      { ...issue, state: "FAILED", reason: "READING_LAYOUT_INPUT_CHANGED" },
      { ...issue, task_id: "other", state: "FAILED", reason: "private details" },
    ],
  };
  render(panel({ ...session, stage_health: [failed] }));
  if (!screen.queryByText("逐字稿版本或音频缺口已变化，旧分段未生效"))
    await userEvent.click(screen.getByRole("button", { name: /校对/ }));
  expect(screen.getByText("逐字稿版本或音频缺口已变化，旧分段未生效")).toBeVisible();
  expect(screen.getByText("未恢复失败，请核对任务记录")).toBeVisible();
  expect(screen.queryByText(/private details/)).toBeNull();
});
it("互斥计数扣除已恢复、已替代，待核对不重复计作失败", () => {
  expect(
    totals([
      {
        ...stage,
        failures: 3,
        unrecovered_failures: 2,
        counts: { ...counts, cancelled: 1, completed: 1, replaced: 1, checking: 1 },
      },
    ]),
  ).toMatchObject({
    total: 6,
    held: 1,
    failed: 1,
    checking: 1,
    failures: 2,
    restored: 1,
    cancelled: 1,
    completed: 1,
    replaced: 1,
  });
});

const measured: Session = {
  ...session,
  ended_at: at,
  session_state: "CLOSED",
  stage_health: [],
  analysis_progress: {
    summary_state: "READY",
    summary_message: "正式报告可读",
    task_id: "published",
    audio_bps: 9986,
    transcript_bps: 6542,
    correction_bps: 6542,
    timeline_bps: 6542,
    empty_asr_ms: 2628150,
    empty_asr_ranges: [],
    audio_gap_count: 2,
    audio_gaps: [
      { start_ms: 1200, end_ms: 1430 },
      { start_ms: 7620812, end_ms: 7631070 },
    ],
  },
};

it("同一面板区分未登记与识别无文字，只允许定位已核验的同场原声", async () => {
  const user = userEvent.setup();
  const seek = vi.fn();
  render(panel(measured, { ...inspection, seek: { current: seek } }));
  expect(screen.getByText("正文覆盖 65.42%")).toBeVisible();
  expect(screen.getAllByLabelText("本场处理概况")).toHaveLength(1);
  const section = within(screen.getByRole("region", { name: "已登记媒体覆盖率" }));
  const toggle = section.getByRole("button", { name: /媒体覆盖与缺口/ });
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(toggle).toHaveTextContent("识别无文字 00:43:48.150");
  expect(toggle).toHaveTextContent("未登记音频 2 处");
  expect(section.getByText(/无文字不能直接判定/)).toBeVisible();
  await user.click(section.getByText("音频缺口 2 处"));
  expect(section.getByText("02:07:00.812–02:07:11.070")).toBeVisible();
  expect(section.getAllByRole("button", { name: /回放音频缺口/ })).toHaveLength(1);
  await user.click(section.getByRole("button", { name: "回放音频缺口 00:00:01.200" }));
  expect(seek).toHaveBeenCalledWith(1200);
});

it("缺少范围时不虚构缺口，键盘展开覆盖信息，索引来自其他场次禁止跳转", async () => {
  const user = userEvent.setup();
  const { analysis_progress: p } = measured;
  if (!p || !inspection.playback) throw Error("缺少测试数据");
  const { rerender } = render(
    panel({ ...measured, analysis_progress: { ...p, audio_gap_count: 0, audio_gaps: [] } }),
  );
  const toggle = screen.getByRole("button", { name: /媒体覆盖与缺口/ });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  toggle.focus();
  await user.keyboard("{Enter}");
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  rerender(
    panel(measured, { ...inspection, playback: { ...inspection.playback, session_id: "other" } }),
  );
  await user.click(screen.getByText("音频缺口 2 处"));
  expect(screen.queryByRole("button", { name: /回放音频缺口/ })).toBeNull();
});

it("独立恢复后仅允许对照已登记原声，保留整场缺口和任务定位门禁", async () => {
  const user = userEvent.setup();
  if (!inspection.playback) throw Error("缺少索引");
  const pending = { ...inspection, playback: { ...inspection.playback, media_gap_pending: true } };
  const item: Session = {
    ...measured,
    platform_state: "OFFLINE",
    recording_state: "RECOVERED",
    recording_validation_state: "PARTIAL",
    stage_health: [stage],
  };
  const { rerender } = render(panel(item, pending));
  await user.click(screen.getByText("音频缺口 2 处"));
  expect(screen.getByRole("button", { name: "回放音频缺口 00:00:01.200" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "定位录像" })).toBeNull();
  expect(screen.queryByRole("button", { name: "回放音频缺口 02:07:00.812" })).toBeNull();
  rerender(panel({ ...item, recording_validation_state: "PENDING" }, pending));
  expect(screen.queryByRole("button", { name: /回放音频缺口/ })).toBeNull();
  rerender(
    panel(item, {
      ...pending,
      playback: {
        ...pending.playback,
        media_gaps: [{ kind: "GAP", start_ms: 1100, end_ms: 1500, segment_id: null }],
      },
    }),
  );
  expect(screen.queryByRole("button", { name: /回放音频缺口/ })).toBeNull();
});
