import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { liveDetailInterval } from "../../api/live";
import { RecordingDiagnostics } from "./RecordingDiagnostics";
import { SummaryStatus } from "./SummaryStatus";

const progress: ApiSchemas["LiveAnalysisProgress"] = {
  audio_bps: 9999,
  transcript_bps: 9999,
  correction_bps: 9999,
  timeline_bps: 7121,
  summary_state: "FAILED",
  summary_message: "总结输出达到上限",
  task_id: "3fc1a950-5308-44b0-a9f2-e98a4189c411",
};
it("区分总结任务失败与等待，提供真实任务链接和回看入口", async () => {
  const open = vi.fn();
  const { rerender } = render(<SummaryStatus progress={progress} open={open} />);
  expect(screen.getByRole("alert")).toHaveTextContent("总结输出达到上限");
  expect(screen.getByRole("link")).toHaveAttribute("href", "/tasks/" + String(progress.task_id));
  await userEvent.setup().click(screen.getByRole("button", { name: "查看逐字稿" }));
  expect(open).toHaveBeenCalledOnce();
  rerender(
    <SummaryStatus
      progress={{
        ...progress,
        summary_state: "WAITING",
        summary_message: "等待预算",
        task_id: null,
      }}
      open={open}
    />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("等待预算");
  expect(screen.queryByRole("link")).toBeNull();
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

it.each(["WAITING", "PROCESSING", "READY", "FAILED", "CANCELLED", "NONE"] as const)(
  "总结状态 %s 仅在等待、生成或读取时显示动画",
  (summary_state) => {
    const { container } = render(
      <SummaryStatus progress={{ ...progress, summary_state }} open={vi.fn()} />,
    );
    expect(!!container.querySelector("svg.motion-safe\\:animate-spin")).toBe(
      ["WAITING", "PROCESSING", "READY"].includes(summary_state),
    );
  },
);
