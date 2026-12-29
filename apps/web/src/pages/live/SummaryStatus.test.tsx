import { render as renderView, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { liveDetailInterval } from "../../api/live";
import { RecordingDiagnostics } from "./RecordingDiagnostics";
import { panelStatus } from "./readingStatus";
import { buildStages } from "./progressModel";
import { session } from "../../test/liveWorkbench";
import { SummaryStatus } from "./SummaryStatus";

function render(view: ReactElement) {
  return renderView(view, { wrapper: MemoryRouter });
}

const progress: ApiSchemas["LiveAnalysisProgress"] = {
  audio_bps: 9999,
  transcript_bps: 9999,
  correction_bps: 9999,
  timeline_bps: 7121,
  summary_state: "FAILED",
  summary_message: "总结输出达到上限",
  task_id: "3fc1a950-5308-44b0-a9f2-e98a4189c411",
};
it("区分总结任务失败与等待，只按状态提供真实任务链接和时间轴入口", async () => {
  const openTimeline = vi.fn();
  const { rerender } = render(
    <SummaryStatus progress={progress} openTimeline={openTimeline} sessionId="live" />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent("总结输出达到上限");
  expect(screen.getByRole("link", { name: "查看任务" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=live&kind=live.summary",
  );
  expect(screen.queryByRole("button", { name: "查看逐字稿" })).toBeNull();
  await userEvent.setup().click(screen.getByRole("button", { name: "查看时间轴" }));
  expect(openTimeline).toHaveBeenCalledOnce();
  rerender(
    <SummaryStatus
      progress={{
        ...progress,
        summary_state: "WAITING",
        summary_message: "等待预算",
        task_id: null,
      }}
      openTimeline={openTimeline}
    />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("等待预算");
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByRole("button", { name: "查看时间轴" })).toBeVisible();
});

it("关场后补读任务状态，录制诊断不再展示覆盖率", async () => {
  const session: ApiSchemas["LiveSession"] = {
    id: "live",
    content_id: "content",
    creator_id: "creator",
    platform: "bilibili",
    session_state: "CLOSED",
    platform_state: "OFFLINE",
    recording_state: "STOPPED",
    ai_state: "PARTIAL_SUCCESS",
    analysis_progress: progress,
    started_at: null,
    ended_at: "2026-12-21T10:14:49Z",
    detected_at: "2026-12-21T09:54:32Z",
    lag_ms: null,
    revision: 1,
    recorded_ms: 1099429,
    recording_stop_reason: "STREAM_ENDED",
  };
  expect(liveDetailInterval(session)).toBe(30000);
  render(<RecordingDiagnostics session={session} gapPending={false} />);
  await userEvent.setup().click(screen.getByRole("button", { name: "录制诊断" }));
  expect(screen.getByRole("dialog")).not.toHaveTextContent("已登记媒体覆盖率");
  expect(screen.getByRole("dialog")).not.toHaveTextContent("主题时间轴引用覆盖");
  expect(screen.queryByText("99.99%")).toBeNull();
});

it.each([
  "WAITING",
  "PROCESSING",
  "READY",
  "PARTIAL",
  "FAILED",
  "CANCELLED",
  "UNAVAILABLE",
] as const)("总结状态 %s 正文只用静态文档插图，动效交给页签", (summary_state) => {
  const { container } = render(<SummaryStatus progress={{ ...progress, summary_state }} />);
  const art = container.querySelector("[data-reading-placeholder]");
  expect(art).toHaveAttribute("aria-hidden", "true");
  expect(screen.getByRole("heading")).toHaveClass("text-ink");
  expect(art?.querySelectorAll("svg")).toHaveLength(1);
  expect(art).toHaveAttribute("data-reading-placeholder", "总结");
  expect(art?.querySelector("svg path[fill-opacity]")).toBeTruthy();
  expect(container.querySelector('[class*="animate-spin"]')).toBeNull();
});

it.each([
  ["FAILED", "alert"],
  ["CANCELLED", "status"],
  ["UNAVAILABLE", "status"],
] as const)("总结状态 %s 保留告警语义，正文不重复状态色", (summary_state, role) => {
  render(<SummaryStatus progress={{ ...progress, summary_state }} />);

  expect(screen.getByRole("heading")).toHaveClass("text-ink");
  expect(screen.getByRole(role).querySelector("[data-reading-placeholder]")).toHaveClass(
    "text-muted/65",
  );
});

it("没有可用逐字稿时显示确定原因，不保留生成动画或任务链接", () => {
  render(
    <SummaryStatus
      progress={{
        ...progress,
        summary_state: "UNAVAILABLE",
        transcript_bps: 0,
        summary_message: "已登记的音频未形成可用逐字稿，因此未生成整场总结。",
        task_id: null,
      }}
    />,
  );

  const status = screen.getByRole("status");
  expect(status.querySelector("[data-reading-placeholder]")).toHaveClass("text-muted/65");
  expect(status.querySelector('[class*="animate-spin"]')).toBeNull();
  expect(screen.getByRole("heading")).toHaveTextContent("未生成整场总结");
  expect(screen.getByRole("status")).toHaveTextContent("未形成可用逐字稿");
  expect(screen.queryByRole("link")).toBeNull();
});

it("等待时只展示具体原因和可用操作，保持静止", async () => {
  const openTimeline = vi.fn();
  const { container } = render(
    <SummaryStatus
      progress={{
        ...progress,
        summary_state: "WAITING",
        summary_message: "等待尾段处理",
        task_id: null,
      }}
      openTimeline={openTimeline}
    />,
  );

  expect(screen.getByRole("status")).toHaveAttribute("aria-description", "等待处理");
  expect(screen.getByRole("status")).not.toHaveTextContent(/下播整场总结|等待处理/);
  expect(screen.getByRole("status")).toHaveTextContent("等待尾段处理");
  expect(screen.getByRole("status")).not.toHaveTextContent("正式总结需要一些时间");
  const status = screen.getByRole("status");
  const icon = status.querySelector("[data-reading-placeholder]");
  const description = screen.getByRole("heading", { name: "等待尾段处理" });
  expect(status.querySelector("p")).toBeNull();
  const action = screen.getByRole("button", { name: "查看时间轴" });
  expect(icon).not.toBeNull();
  expect(description).not.toBeNull();
  if (!icon) throw Error("缺少总结状态结构");
  expect(icon.compareDocumentPosition(description) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(
    description.compareDocumentPosition(action) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(container.querySelector("[data-reading-placeholder]")).not.toBeNull();
  expect(container.querySelectorAll(".fi-skeleton")).toHaveLength(0);
  const user = userEvent.setup();
  expect(status.parentElement).toHaveClass("items-center", "justify-center");
  expect(screen.queryByRole("button", { name: "查看逐字稿" })).toBeNull();
  expect(action).toHaveClass("text-accent", "bg-transparent");
  await user.click(action);
  expect(openTimeline).toHaveBeenCalledOnce();
});

it("跨阶段等待、执行区分虚实并保留操作，正文不重复页签动效，任务入口保留站内路由", async () => {
  function Location() {
    const { pathname, search } = useLocation();
    return <span>{pathname + search}</span>;
  }
  const page = (active: boolean) => (
    <>
      <SummaryStatus
        sessionId="live"
        openTimeline={vi.fn()}
        progress={{
          ...progress,
          summary_state: active ? "PROCESSING" : "WAITING",
          summary_wait_reason: active ? null : "CONTINUE",
          summary_message: active ? "正在生成详述并汇编发布。" : "等待调度详述与发布。",
        }}
      />
      <Location />
    </>
  );
  const { rerender } = render(page(false));
  const status = screen.getByRole("status");
  const art = status.querySelector("[data-reading-placeholder]");
  const link = screen.getByRole("link", { name: "查看任务" });
  link.focus();
  expect(status).toHaveAttribute("aria-description", "等待下一步调度");
  expect(status.textContent).toBe("等待调度详述与发布");
  expect(art).toHaveClass("text-muted/65");
  expect(art?.querySelector("[stroke-dasharray]")).toBeTruthy();
  rerender(page(true));
  expect(status.querySelector("[data-reading-placeholder]")).toBe(art);
  expect(art).toHaveClass("text-muted/65");
  expect(art?.querySelector("[stroke-dasharray]")).toBeNull();
  expect(status.querySelector('[class*="animate-spin"]')).toBeNull();
  expect(art?.querySelectorAll("svg")).toHaveLength(1);
  expect(status.querySelector('[class*="animate-pulse"]')).toBeNull();
  expect(status).toHaveAttribute("aria-description", "处理中");
  expect(status.textContent).toBe("正在生成详述并汇编发布");
  expect(link).toHaveFocus();
  await userEvent.setup().click(link);
  expect(screen.getByText("/tasks?live_session_id=live&kind=live.summary")).toBeVisible();
});

it.each(["READY", "PARTIAL"] as const)(
  "进度 %s 但读取结束仍无正文时不能声称已完成",
  (summary_state) => {
    render(<SummaryStatus progress={{ ...progress, summary_state, summary_message: "已发布" }} />);
    expect(screen.getByRole("status")).toHaveTextContent("暂未读到已发布的总结");
    expect(screen.getByRole("status")).toHaveAttribute("aria-description", "待核对");
    expect(screen.getByRole("status")).not.toHaveTextContent(/已完成|部分完成/);
  },
);

it("同时提供时间轴和任务入口时突出任务，均为无图标文字操作", () => {
  render(
    <SummaryStatus
      progress={{ ...progress, summary_state: "WAITING", task_id: progress.task_id }}
      openTimeline={vi.fn()}
    />,
  );

  const timeline = screen.getByRole("button", { name: "查看时间轴" });
  const task = screen.getByRole("link", { name: "查看任务" });
  expect(timeline).toHaveClass("text-secondary", "bg-transparent");
  expect(task).toHaveClass("text-accent", "bg-transparent");
  expect(task.querySelector("svg")).toBeNull();
  expect(timeline.querySelector("svg")).toBeNull();
});

it.each([
  ["WAITING", true],
  ["PROCESSING", true],
  ["FAILED", true],
  ["READY", false],
  ["CANCELLED", false],
  ["UNAVAILABLE", false],
] as const)("状态 %s 按是否可处理决定是否显示时间轴按钮", (state, timeline) => {
  render(
    <SummaryStatus
      progress={{ ...progress, summary_state: state, task_id: progress.task_id }}
      openTimeline={vi.fn()}
    />,
  );

  expect(screen.queryByRole("button", { name: "查看时间轴" }) !== null).toBe(timeline);
  expect(screen.getByRole("link", { name: "查看任务" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "查看逐字稿" })).toBeNull();
});

it("版本不可用时只按实际原因说明，不误报缺少逐字稿", () => {
  render(
    <SummaryStatus
      progress={{
        ...progress,
        summary_state: "UNAVAILABLE",
        summary_message: "本轮总结发布版本不可用，请核对任务结果和报告引用。",
      }}
    />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("本轮总结发布版本不可用");
  expect(screen.getByRole("status")).not.toHaveTextContent("逐字稿");
  expect(screen.getByRole("link", { name: "查看任务" })).toHaveClass("text-accent");
});

it("长时间等待时保持静态，保留原因、时长和本场任务范围", () => {
  render(
    <SummaryStatus
      sessionId="live"
      progress={{
        ...progress,
        summary_state: "WAITING",
        summary_wait_reason: "TEXT",
        summary_idle_seconds: 96,
        summary_message: "正在等待直播转写、逐字稿校对和语义分段收尾。",
        task_id: null,
      }}
    />,
  );
  const status = screen.getByRole("status");
  expect(status).toHaveAttribute("aria-description", "等待文字收尾");
  expect(screen.getByRole("heading")).toHaveTextContent(/^等待逐字稿完成$/);
  expect(status).not.toHaveTextContent("语义分段收尾");
  expect(screen.getByRole("heading")).toHaveClass("text-ink");
  expect(status).toHaveTextContent("1 分 36 秒");
  expect(status.querySelector('[class*="animate-spin"]')).toBeNull();
  expect(screen.getByRole("link", { name: "查看任务" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=live",
  );
});

it.each([
  ["NONE", "", "暂无下播整场总结"],
  ["PROCESSING", "正在整理分章。", "正在整理分章"],
  ["WAITING", "等待可用预算。", "等待可用预算"],
  ["FAILED", "总结处理失败，请查看任务记录。", "总结生成失败"],
  ["FAILED", "", "总结生成失败"],
  ["CANCELLED", "总结任务已取消。", "总结任务已取消"],
  ["READY", "已发布", "暂未读到已发布的总结"],
] as const)(
  "总结 %s 只说明一次当前状态，后续建议独立展示",
  (summary_state, summary_message, title) => {
    render(<SummaryStatus progress={{ ...progress, summary_state, summary_message }} />);
    const heading = screen.getByRole("heading", { name: title });
    const detail = summary_state === "READY" ? "请稍后重新查看。" : "";
    expect(heading.parentElement?.textContent).toBe(title + detail);
  },
);

it.each([
  [0, null, "无可用逐字稿"],
  [0, progress.task_id, "总结不可用"],
  [null, null, "总结不可用"],
  [9800, null, "总结不可用"],
] as const)(
  "页签与处理进度按已知的逐字稿覆盖和任务区分原因 %s / %s",
  (transcript_bps, task_id, label) => {
    const live = {
      ...session,
      analysis_progress: {
        ...progress,
        summary_state: "UNAVAILABLE" as const,
        transcript_bps,
        task_id,
      },
    };
    const tab = panelStatus(live, "总结", { readable: false, loading: false, failed: false });
    expect(tab.label).toBe(label);
    const stage = buildStages(live).find((s) => s.kind === "live.summary");
    expect(stage?.badge.label).toBe(label);
    expect(stage?.attention).toBe(true);
  },
);

it.each([
  ["ARCHIVE", "尾片仍在核验封存，完成后再生成整场总结。", "等待录像封存"],
  ["AUDIO", "关场后音频仍在登记或核验，完成后再生成整场总结。", "等待音频核验"],
  ["CONTINUE", "综述与补充已保存，等待调度详述与发布。", "等待调度详述与发布"],
  [
    "RECONCILE",
    "总结调用结果或费用待核对，确认前不会自动重发。",
    "总结调用结果或费用待核对，确认前不会自动重发",
  ],
] as const)("总结等待 %s 正文精简且保留核对说明，页签提示原文", (reason, message, title) => {
  const analysis_progress = {
    ...progress,
    summary_state: "WAITING" as const,
    summary_wait_reason: reason,
    summary_message: message,
  };
  const tab = panelStatus({ ...session, analysis_progress }, "总结", {
    readable: false,
    loading: false,
    failed: false,
  });
  expect(tab.detail).toBe(message);
  render(<SummaryStatus progress={analysis_progress} tab={tab} />);
  expect(screen.getByRole("heading").textContent).toBe(title);
});

it("总结任务先报错时，正文与页签保持同一故障状态", () => {
  const analysis_progress = {
    ...progress,
    summary_state: "PROCESSING" as const,
    summary_message: "正在生成详述。",
  };
  const tab = panelStatus(
    {
      ...session,
      analysis_progress,
      stage_health: [
        {
          kind: "live.summary",
          stage: "总结",
          state: "FAILED",
          pending: 0,
          running: 0,
          failures: 1,
          unrecovered_failures: 1,
          reconciling: 0,
          retries: 0,
          last_at: session.detected_at,
          last_error: null,
          last_task_id: "task",
          issues: [],
        },
      ],
    },
    "总结",
    { readable: false, loading: false, failed: false },
  );
  expect(tab.tone).toBe("danger");
  render(<SummaryStatus progress={analysis_progress} tab={tab} sessionId="live" />);
  expect(screen.getByRole("alert")).toHaveTextContent(tab.detail);
  expect(screen.getByRole("heading")).toHaveClass("text-ink");
  expect(screen.getByRole("link")).toHaveAttribute(
    "href",
    "/tasks?live_session_id=live&kind=live.summary",
  );
});

it("暂无总结时在文字上方显示浅灰色静态文档插图", () => {
  render(
    <SummaryStatus
      progress={{ ...progress, task_id: null, summary_state: "NONE", summary_message: "" }}
    />,
  );
  expect(screen.getByRole("heading")).toHaveTextContent("暂无下播整场总结");
  const status = screen.getByRole("status");
  const art = status.querySelector('[data-reading-placeholder="总结"]');
  expect(art).toHaveClass("text-muted/65");
  expect(art).toHaveAttribute("aria-hidden", "true");
  expect(art?.querySelector("svg path[fill-opacity]")).toBeTruthy();
  expect(status.querySelector('[class*="animate-spin"]')).toBeNull();
});

it.each([
  ["WAITING", "AUDIO", "等待音频核验", null],
  ["WAITING", "DISPATCH", "等待调度", 20],
  ["PROCESSING", null, "正在整理分章", null],
  ["WAITING", "QUEUE", "排队中", 0],
] as const)("总结占位 %s / %s 使用同一排版，显示阶段「%s」", (state, reason, title, seconds) => {
  render(
    <SummaryStatus
      sessionId="live"
      openTimeline={vi.fn()}
      progress={{
        ...progress,
        summary_state: state,
        summary_wait_reason: reason,
        summary_idle_seconds: seconds,
        summary_message: reason ? "等待处理。" : "正在整理分章。",
      }}
    />,
  );
  const status = screen.getByRole("status");
  expect(status.querySelector('[data-reading-placeholder="总结"]')).toHaveClass("text-muted/65");
  expect(screen.getByRole("heading", { name: title })).toHaveClass("text-ink");
  if (seconds !== null) expect(status).toHaveTextContent("距上次更新 " + String(seconds) + " 秒");
  else expect(status).not.toHaveTextContent("距上次更新");
  expect(screen.getByRole("button", { name: "查看时间轴" }).querySelector("svg")).toBeNull();
  const task = screen.getByRole("link", { name: "查看任务" });
  expect(task).toHaveClass("text-accent");
  expect(task.querySelector("svg")).toBeNull();
  expect(task).toHaveAttribute(
    "href",
    "/tasks?live_session_id=live" +
      (reason === "AUDIO" || reason === "DISPATCH" ? "" : "&kind=live.summary"),
  );
});

it("汇总进度未到且没有正文时保留取消状态与任务入口", () => {
  const item: ApiSchemas["LiveSession"] = {
    ...session,
    analysis_progress: null,
    stage_health: [
      {
        kind: "live.summary",
        stage: "总结",
        state: "CANCELLED",
        pending: 0,
        running: 0,
        failures: 0,
        unrecovered_failures: 0,
        reconciling: 0,
        retries: 0,
        last_at: session.detected_at,
        last_error: null,
        last_task_id: "task",
        issues: [],
      },
    ],
  };
  const tab = panelStatus(item, "总结", { readable: false, loading: false, failed: false });
  expect(tab.label).toBe("已取消");
  render(<SummaryStatus progress={null} tab={tab} sessionId="live" />);
  expect(screen.getByRole("heading", { name: "总结生成已取消" })).toHaveClass("text-ink");
  expect(screen.getByRole("link")).toHaveAttribute(
    "href",
    "/tasks?live_session_id=live&kind=live.summary",
  );
});
