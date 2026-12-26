import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";

import type { ApiSchemas } from "../../api/client";
import { LiveProcessing } from "./LiveProcessing";

const session: ApiSchemas["LiveSession"] = {
  id: "abdcbabc-7360-4619-9c25-6cb25dd355f2",
  creator_id: "63438284-fbd9-4583-b548-efc9a184a34a",
  content_id: "05ee4cf3-1f85-40ce-abee-7d14ee0fa0e4",
  platform: "douyin",
  platform_state: "OFFLINE",
  session_state: "CLOSED",
  recording_state: "STOPPED",
  ai_state: "SUCCESS",
  started_at: "2026-12-21T12:46:37Z",
  ended_at: "2026-12-21T14:14:53Z",
  recorded_ms: 4_942_000,
  lag_ms: null,
  revision: 1,
  detected_at: "2026-12-21T12:46:37Z",
  analysis_progress: {
    audio_bps: 9747,
    transcript_bps: 8062,
    correction_bps: 8062,
    timeline_bps: 8000,
    summary_state: "PARTIAL",
    summary_message: "整场总结已生成，但覆盖不完整；缺失范围见覆盖率和报告说明。",
    task_id: "0c3f2f85-1f15-4f18-83ba-9f6aa5e31d15",
    audio_gap_count: 0,
    transcript_gap_count: 33,
    correction_gap_count: 0,
    timeline_gap_count: 0,
  },
  stage_health: [
    {
      kind: "live.summary",
      stage: "下播整场总结",
      pending: 0,
      running: 0,
      failures: 13,
      unrecovered_failures: 0,
      reconciling: 0,
      retries: 0,
      last_at: "2026-12-22T15:16:40Z",
      last_error: "SUMMARY_TRUNCATED",
      last_task_id: "35c3d896-2465-47c2-96e1-56e11e2ee7a9",
      state: "SUCCESS",
      issues: [],
    },
  ],
};

it("总结任务不可见时保留进度说明，隐藏任务直达链接", async () => {
  const progress = session.analysis_progress;
  if (!progress) throw Error("缺少进度");
  render(
    <MemoryRouter>
      <LiveProcessing session={{ ...session, analysis_progress: { ...progress, task_id: null } }} />
    </MemoryRouter>,
  );
  await userEvent.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const dialog = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  expect(dialog.getByText(progress.summary_message)).toBeVisible();
  expect(dialog.getByText("模型校对覆盖").closest("div")).toHaveTextContent("暂无数据");
  expect(dialog.getByText("分段覆盖").closest("div")).toHaveTextContent("暂无数据");
  expect(dialog.queryByRole("link", { name: "查看当前处理任务" })).toBeNull();
  expect(
    dialog.getAllByRole("link").every((link) => !link.getAttribute("href")?.startsWith("/tasks/")),
  ).toBe(true);
});

it("校对和分段按媒体时长分别展示总覆盖与来源，零覆盖与未知分开", async () => {
  const progress = session.analysis_progress;
  if (!progress) throw Error("缺少进度");
  render(
    <MemoryRouter>
      <LiveProcessing
        session={{
          ...session,
          analysis_progress: {
            ...progress,
            correction_model_bps: 7800,
            reading_bps: 7501,
            reading_model_bps: 7000,
            reading_deterministic_bps: 501,
            reading_fallback_bps: 0,
            timeline_bps: null,
          },
        }}
      />
    </MemoryRouter>,
  );
  await userEvent.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const coverage = within(await screen.findByRole("region", { name: "已登记媒体覆盖率" }));
  expect(coverage.getByText("逐字稿校对覆盖").closest("div")).toHaveTextContent("80.62%");
  expect(coverage.getByText("模型校对覆盖").closest("div")).toHaveTextContent("78.00%");
  expect(coverage.getByText("分段覆盖").closest("div")).toHaveTextContent("75.01%");
  expect(coverage.getByText("模型分段覆盖").closest("div")).toHaveTextContent("70.00%");
  expect(coverage.getByText("原文边界覆盖").closest("div")).toHaveTextContent("5.01%");
  expect(coverage.getByText("系统补偿覆盖").closest("div")).toHaveTextContent("0.00%");
  expect(coverage.getByText("主题时间轴引用覆盖").closest("div")).toHaveTextContent("暂无数据");
  expect(coverage.getByText(/覆盖率不代表质量/)).toBeVisible();
});

it("把已发布但覆盖不完整的总结显示为部分完成", async () => {
  const user = userEvent.setup();
  render(
    <MemoryRouter>
      <LiveProcessing session={session} />
    </MemoryRouter>,
  );

  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const dialog = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  expect(dialog.getByText("本场有阶段待对账或部分完成")).toBeVisible();
  const card = dialog.getByText("下播整场总结").closest("li");
  expect(card).not.toBeNull();
  if (!card) throw new Error("缺少下播整场总结卡片");
  expect(within(card).getByText("部分完成")).toBeVisible();
  expect(
    within(card).getByText("整场总结已生成，但覆盖不完整；缺失范围见覆盖率和报告说明。"),
  ).toBeVisible();
  expect(within(card).queryByText("下播整场总结成功")).not.toBeInTheDocument();
});

it("空识别结束后显示无可用逐字稿，不再保留进行中动画", async () => {
  const user = userEvent.setup();
  const progress = session.analysis_progress;
  if (!progress) throw new Error("测试场次缺少分析进度");
  render(
    <MemoryRouter>
      <LiveProcessing
        session={{
          ...session,
          ai_state: "PARTIAL_SUCCESS",
          stage_health: [],
          task_groups: [],
          analysis_progress: {
            ...progress,
            audio_bps: 3928,
            transcript_bps: 0,
            correction_bps: 0,
            timeline_bps: 0,
            summary_state: "UNAVAILABLE",
            summary_message: "已登记的音频未形成可用逐字稿，因此未生成整场总结。",
            task_id: null,
          },
        }}
      />
    </MemoryRouter>,
  );

  const trigger = screen.getByRole("button", { name: "AI 处理进度" });
  expect(trigger.querySelector("[data-testid=processing-active]")).toBeNull();
  await user.click(trigger);
  const dialog = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  expect(dialog.getByText("本场有阶段待对账或部分完成")).toBeVisible();
  expect(dialog.getAllByText("0.00%").length).toBe(3);
  const card = dialog.getByText("下播整场总结").closest("li");
  expect(card).not.toBeNull();
  if (!card) throw new Error("缺少下播整场总结卡片");
  expect(within(card).getByText("无可用逐字稿")).toBeVisible();
  expect(within(card).getByText(/未生成整场总结/)).toBeVisible();
});

it("分章成功但未发布时，整场状态仍等待接续，不显示成功或执行动画", async () => {
  const user = userEvent.setup();
  const progress = session.analysis_progress;
  if (!progress) throw Error("缺少进度");
  render(
    <MemoryRouter>
      <LiveProcessing
        session={{
          ...session,
          analysis_progress: {
            ...progress,
            summary_state: "WAITING",
            summary_wait_reason: "CONTINUE",
            summary_message: "等待调度综述",
            summary_idle_seconds: 121,
          },
        }}
      />
    </MemoryRouter>,
  );
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText("等待下一步调度")).toBeVisible();
  expect(dialog.queryByText("成功")).toBeNull();
  expect(dialog.getByText(/2 分 1 秒/)).toBeVisible();
});

it("已核验的空识别、等待转写和非空正文覆盖分开显示", async () => {
  const progress = session.analysis_progress;
  if (!progress) throw Error("缺少进度");
  render(
    <MemoryRouter>
      <LiveProcessing
        session={{
          ...session,
          analysis_progress: {
            ...progress,
            empty_asr_ranges: [{ start_ms: 25544, end_ms: 62998 }],
            empty_asr_ms: 37454,
            transcript_gap_count: 1,
            transcript_bps: 7535,
          },
        }}
      />
    </MemoryRouter>,
  );
  await userEvent.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const coverage = within(await screen.findByRole("region", { name: "已登记媒体覆盖率" }));
  expect(coverage.getByText(/未返回文字的音频共 37.454 秒/)).toBeVisible();
  expect(coverage.getByText(/1 段音频尚无已核验的转写结果/)).toBeVisible();
  expect(coverage.getByText("75.35%")).toBeVisible();
});
