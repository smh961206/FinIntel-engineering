import { render as renderView, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { liveDetailInterval } from "../../api/live";
import { RecordingDiagnostics } from "./RecordingDiagnostics";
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
  "NONE",
  "UNAVAILABLE",
] as const)("总结状态 %s 仅在执行时显示加载反馈", (summary_state) => {
  const { container } = render(<SummaryStatus progress={{ ...progress, summary_state }} />);
  expect(container.querySelector("[data-reading-placeholder]") !== null).toBe(
    ["WAITING", "PROCESSING"].includes(summary_state),
  );
  expect(container.querySelector("svg.motion-safe\\:animate-spin") !== null).toBe(
    summary_state === "PROCESSING",
  );
  expect(container.querySelector("[data-summary-state-icon]") !== null).toBe(
    !["WAITING", "PROCESSING"].includes(summary_state),
  );
});

it.each(["FAILED", "CANCELLED", "UNAVAILABLE"] as const)(
  "总结状态 %s 使用橙色错误提醒",
  (summary_state) => {
    render(<SummaryStatus progress={{ ...progress, summary_state }} />);

    expect(screen.getByText(/下播整场总结|暂无可总结的逐字稿/)).toHaveClass("text-warning");
    expect(document.querySelector("[data-summary-state-icon]")).toHaveClass("text-warning");
  },
);

it("没有可用逐字稿时显示确定原因，不保留生成动画或任务链接", () => {
  render(
    <SummaryStatus
      progress={{
        ...progress,
        summary_state: "UNAVAILABLE",
        summary_message: "已登记的音频未形成可用逐字稿，因此未生成整场总结。",
        task_id: null,
      }}
    />,
  );

  expect(screen.getByRole("status")).toHaveTextContent("暂无可总结的逐字稿");
  expect(screen.getByRole("status")).toHaveTextContent("未形成可用逐字稿");
  expect(screen.queryByRole("link")).toBeNull();
});

it("等待生成总结时只排列状态、描述和按钮，保持静止", async () => {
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

  expect(screen.getByRole("status")).toHaveTextContent("下播整场总结等待处理");
  expect(screen.getByRole("status")).toHaveTextContent("等待尾段处理");
  expect(screen.getByRole("status")).not.toHaveTextContent("正式总结需要一些时间");
  const status = screen.getByRole("status");
  const icon = status.querySelector("[data-reading-placeholder]");
  const description = status.querySelector("p");
  const action = screen.getByRole("button", { name: "查看时间轴" });
  expect(icon).not.toBeNull();
  expect(description).not.toBeNull();
  if (!icon || !description) throw Error("缺少总结状态结构");
  expect(icon.compareDocumentPosition(description) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(
    description.compareDocumentPosition(action) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(container.querySelector("[data-reading-placeholder]")).not.toBeNull();
  expect(container.querySelectorAll(".fi-skeleton")).toHaveLength(0);
  const user = userEvent.setup();
  expect(status.parentElement).toHaveClass("items-center", "justify-center");
  expect(screen.queryByRole("button", { name: "查看逐字稿" })).toBeNull();
  expect(action).toHaveClass("bg-accent");
  await user.click(action);
  expect(openTimeline).toHaveBeenCalledOnce();
});

it("跨阶段等待、执行共用图标与操作，指示环不闪烁，任务入口保留站内路由", async () => {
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
  expect(status).toHaveTextContent("等待下一步调度");
  rerender(page(true));
  expect(status.querySelector("[data-reading-placeholder]")).toBe(art);
  expect(status.querySelectorAll("svg.motion-safe\\:animate-spin")).toHaveLength(1);
  expect(art?.querySelector("svg.motion-safe\\:animate-spin")).toHaveClass("motion-reduce:hidden");
  expect(status.querySelector('[class*="animate-pulse"]')).toBeNull();
  expect(status).toHaveTextContent("下播整场总结处理中");
  expect(status).toHaveTextContent("正在生成详述并汇编发布。");
  expect(link).toHaveFocus();
  await userEvent.setup().click(link);
  expect(screen.getByText("/tasks?live_session_id=live&kind=live.summary")).toBeVisible();
});

it.each(["READY", "PARTIAL"] as const)(
  "进度 %s 但读取结束仍无正文时不能声称已完成",
  (summary_state) => {
    render(<SummaryStatus progress={{ ...progress, summary_state, summary_message: "已发布" }} />);
    expect(screen.getByRole("status")).toHaveTextContent("暂未读到已发布的下播整场总结");
    expect(screen.getByRole("status")).toHaveTextContent("待核对");
    expect(screen.getByRole("status")).not.toHaveTextContent(/已完成|部分完成/);
  },
);

it("同时提供时间轴和任务入口时一个主按钮、一个次按钮", () => {
  render(
    <SummaryStatus
      progress={{ ...progress, summary_state: "WAITING", task_id: progress.task_id }}
      openTimeline={vi.fn()}
    />,
  );

  expect(screen.getByRole("button", { name: "查看时间轴" })).toHaveClass("bg-accent");
  expect(screen.getByRole("link", { name: "查看任务" })).toHaveClass("bg-surface", "text-ink");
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
