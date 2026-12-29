import { act, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { SessionStatusBadge, SessionInfo } from "./SessionInfo";
import { RecordingDiagnostics } from "./RecordingDiagnostics";
import { it, expect, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { RecordingNotice } from "./RecordingNotice";
import { processData } from "./recordingProcessData";
import { matchesLiveSession } from "./sessionPresentation";
import { StateBadge } from "../creatorUi";
import { TaskStatusBadge } from "../../components/taskStatus";

function DetailSession({
  session,
  gapPending = false,
}: {
  session: ApiSchemas["LiveSession"];
  gapPending?: boolean;
}) {
  return (
    <>
      <SessionInfo session={session} name="博主" detail />
      <RecordingDiagnostics session={session} gapPending={gapPending} />
    </>
  );
}

const sample: ApiSchemas["LiveSession"] = {
  id: "live",
  content_id: "content",
  creator_id: "owner",
  platform: "bilibili",
  platform_state: "LIVE",
  session_state: "ACTIVE",
  recording_state: "STOPPED",
  ai_state: "UNKNOWN",
  started_at: null,
  ended_at: null,
  recorded_ms: 50000,
  lag_ms: null,
  revision: 2,
  detected_at: "2026-12-18T00:00:00Z",
  recording_stop_reason: "NETWORK",
  reconnect_attempt: 2,
};

it("媒体核验延期不影响录制徽标", () => {
  render(
    <SessionStatusBadge
      session={{
        ...sample,
        recording_state: "RECORDING",
        reconnect_attempt: 0,
        recording_validation_state: "PENDING",
      }}
    />,
  );
  expect(screen.getByText("直播中 · 录制中")).toBeVisible();
  expect(screen.queryByText(/核验/)).toBeNull();
  expect(screen.queryByText(/直播中但未录制/)).toBeNull();
});

it("分片复核不改变正常结束状态", () => {
  render(
    <SessionStatusBadge
      session={{
        ...sample,
        session_state: "CLOSED",
        recording_state: "STOPPED",
        recording_stop_reason: "STREAM_ENDED",
        reconnect_attempt: 0,
        recording_validation_state: "PARTIAL",
      }}
    />,
  );
  expect(screen.getByText("已结束")).toBeVisible();
  expect(screen.queryByText(/复核/)).toBeNull();
});

it("博主、直播和任务状态标签共用尺寸、圆点和语义色，保留各自文案", () => {
  render(
    <>
      <StateBadge active />
      <TaskStatusBadge state="SUCCESS" />
      <SessionStatusBadge
        session={{ ...sample, session_state: "CLOSED", recording_stop_reason: "STREAM_ENDED" }}
      />
      <SessionStatusBadge
        session={{ ...sample, recording_state: "RECORDING", reconnect_attempt: 0 }}
      />
    </>,
  );
  for (const label of ["已启用", "成功", "已结束"]) {
    const badge = screen.getByText(label, { exact: true });
    expect(badge).toHaveClass("rounded-full", "border", "font-medium", "min-h-5");
    expect(badge.querySelector('[aria-hidden="true"]')).toHaveClass("size-1.5", "bg-current");
  }
  expect(screen.getByText("已启用")).toHaveClass("border-success/20", "bg-success/10");
  expect(screen.getByText("成功")).toHaveClass("border-success/20", "bg-success/10");
  expect(screen.getByText("已结束")).toHaveClass("bg-surface-muted", "text-secondary");
  expect(
    screen.getByText("直播中 · 录制中").parentElement?.querySelector('[aria-hidden="true"]'),
  ).toHaveClass("bg-recording");
});

it("直播中未录制保留业务告警，恢复后撤下提示", async () => {
  const user = userEvent.setup();
  const { rerender } = render(<RecordingNotice session={sample} detail />);
  expect(screen.getByRole("alert")).toHaveTextContent("直播中但未录制，详情请查看录制诊断");
  expect(screen.queryByRole("tooltip")).toBeNull();
  const trigger = screen.getByRole("button", { name: "录制中断" });
  await user.hover(trigger);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/直播中但未录制.*详情请查看录制诊断/);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("tooltip")).toBeNull();
  await user.click(trigger);
  rerender(<RecordingNotice session={{ ...sample, recording_state: "RECORDING" }} detail />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText(/累计自动重试|媒体连接中断/)).toBeNull();
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("可自动恢复的临时失败显示等待自动重试，不把重试次数贴在录制徽标上", async () => {
  const user = userEvent.setup();
  const { rerender } = render(
    <RecordingNotice
      session={{
        ...sample,
        recording_state: "RETRY_WAIT",
        recording_stop_reason: "PRECHECK",
        reconnect_attempt: 1,
      }}
      detail
    />,
  );
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(
    "直播中，等待自动重试，系统会在下一轮确认仍在直播后继续自动尝试，不需要手动操作。",
  );
  const retry = screen.getByRole("button", { name: "等待自动重试" });
  await user.hover(retry);
  expect(screen.getByRole("tooltip")).toHaveTextContent(
    /直播中，等待自动重试.*系统会在下一轮确认仍在直播后继续自动尝试/,
  );
  expect(retry).not.toHaveTextContent("1次");

  rerender(
    <RecordingNotice
      session={{ ...sample, recording_state: "RECORDING", reconnect_attempt: 2 }}
      detail
    />,
  );
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("录制中")).not.toHaveTextContent("2次");
  expect(screen.queryByText(/累计自动重试/)).toBeNull();
});

it("首片前流结束，服务端已确认自动重试时不闪成已停止", () => {
  render(
    <RecordingNotice
      session={{
        ...sample,
        recording_state: "RETRY_WAIT",
        recording_stop_reason: "STREAM_ENDED",
        reconnect_attempt: 0,
        recorded_ms: 0,
      }}
      detail
    />,
  );
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("button", { name: "等待自动重试" })).toBeVisible();
  expect(screen.getByRole("status")).toHaveTextContent(
    "直播中，等待自动重试，系统会在下一轮确认仍在直播后继续自动尝试",
  );
});

it.each(["NETWORK", "TIMEOUT"] as const)("直播断流 %s 只按服务端当前状态预告续录", (reason) => {
  const session = { ...sample, recording_stop_reason: reason };
  const view = render(<SessionStatusBadge session={session} />);
  expect(screen.getByText("直播中 · 录制中断")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("直播中但未录制");
  expect(screen.queryByText(/等待自动重试/)).toBeNull();
  view.rerender(<SessionStatusBadge session={{ ...session, recording_state: "RETRY_WAIT" }} />);
  expect(screen.getByText("直播中 · 等待自动重试")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

it.each([0, 2])("历史重试 %i 次不能证明仍会自动续录，流结束后等待平台确认", (attempt) => {
  const session: ApiSchemas["LiveSession"] = {
    ...sample,
    recording_state: "STOPPED",
    recording_stop_reason: "STREAM_ENDED",
    reconnect_attempt: attempt,
    recorded_ms: 215986,
  };
  render(<SessionStatusBadge session={session} />);
  expect(screen.getByText("等待下播确认 · 已停止")).toBeVisible();
  expect(screen.queryByText(/直播中但未录制/)).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(/^媒体流已结束/);
  expect(screen.queryByText(/等待自动重试/)).toBeNull();
});

it("自然 EOF 后有新的在播确认且仍未续录才告警", () => {
  const session: ApiSchemas["LiveSession"] = {
    ...sample,
    platform_state: "LIVE",
    recording_state: "STOPPED",
    recording_stop_reason: "STREAM_ENDED",
    recording_live_after_stop: true,
    recorded_ms: 95000,
  };
  render(<SessionStatusBadge session={session} />);
  expect(screen.getByText("直播中 · 已停止")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("直播中但未录制");
});

it("流已正常封存但平台状态暂时未知时保留等待下播确认", () => {
  render(
    <SessionStatusBadge
      session={{
        ...sample,
        platform_state: "UNKNOWN",
        recording_state: "STOPPED",
        recording_stop_reason: "STREAM_ENDED",
        reconnect_attempt: 0,
        recorded_ms: 321879,
      }}
    />,
  );
  expect(screen.getByText("等待下播确认 · 已停止")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

it.each(["bilibili", "douyin"] as const)("%s 等待下播确认，重获 LIVE 才告警", (platform) => {
  const draining = {
    ...sample,
    platform,
    platform_state: "OFFLINE" as const,
    recording_state: "RECORDING",
    recording_stop_reason: null,
  };
  const view = render(<SessionStatusBadge session={draining} />);
  expect(screen.getByText("等待下播确认 · 录制中")).toBeVisible();
  const stopped = {
    ...draining,
    recording_state: "STOPPED",
    recording_stop_reason: "OFFLINE" as const,
  };
  view.rerender(<SessionStatusBadge session={stopped} />);
  expect(screen.getByText("等待下播确认 · 已停止")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(matchesLiveSession(stopped, "等待下播确认 已停止")).toBe(true);
  expect(matchesLiveSession(stopped, "直播中")).toBe(false);
  view.rerender(<SessionStatusBadge session={{ ...stopped, platform_state: "UNKNOWN" }} />);
  expect(screen.getByText("等待下播确认 · 已停止")).toBeVisible();
  view.rerender(<SessionStatusBadge session={{ ...stopped, platform_state: "LIVE" }} />);
  expect(screen.getByText("直播中 · 已停止")).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent("直播中但未录制");
  view.rerender(<SessionStatusBadge session={{ ...stopped, session_state: "CLOSED" }} />);
  expect(screen.getByText("已结束")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

it.each(["bilibili", "douyin"] as const)("%s 停滞后按新样本计时", async (platform) => {
  vi.useFakeTimers();
  try {
    const live = {
      ...sample,
      platform,
      recording_state: "RECORDING",
      recording_stop_reason: null,
      recorded_ms: 300176,
      recording_estimate_ms: 318174,
    };
    const detail = (session: ApiSchemas["LiveSession"]) => (
      <>
        <SessionStatusBadge session={session} />
        <SessionInfo session={session} name="博主" detail />
      </>
    );
    const view = render(detail(live));
    const clock = screen.getByRole("button", { name: "00:05:18" });
    act(() => clock.focus());
    await act(() => vi.advanceTimersByTime(9000));
    expect(clock).toHaveTextContent("约00:05:27");
    const stalled = { ...live, recording_input_stalled: true, recording_estimate_ms: null };
    view.rerender(detail(stalled));
    expect(clock).toHaveFocus();
    expect(clock).toHaveTextContent(/^00:05:00$/);
    expect(screen.getByRole("tooltip")).toHaveTextContent("已暂停估算");
    const badge = screen.getByText("直播中 · 媒体接收停滞").parentElement;
    expect(badge).toHaveClass("text-warning");
    expect(badge?.querySelector('[aria-hidden="true"]')).not.toHaveClass("bg-recording");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("暂未收到新媒体");
    view.rerender(detail({ ...stalled, platform_state: "UNKNOWN" }));
    expect(screen.getByText("直播状态待确认 · 媒体接收停滞")).toBeVisible();
    await act(() => vi.advanceTimersByTime(15000));
    expect(clock).toHaveTextContent(/^00:05:00$/);
    view.rerender(detail({ ...live, recording_estimate_ms: 320200 }));
    expect(screen.getByText("直播中 · 录制中")).toBeVisible();
    expect(clock).toHaveFocus();
    expect(clock).toHaveTextContent("约00:05:20");
    await act(() => vi.advanceTimersByTime(1000));
    expect(clock).toHaveTextContent("约00:05:21");
  } finally {
    vi.useRealTimers();
  }
});

it("列表和搜索同时显示媒体停滞并忽略旧估算，媒体待核验不暗示仍在收件", () => {
  const session = {
    ...sample,
    platform_state: "UNKNOWN" as const,
    recording_state: "RECORDING",
    recording_input_stalled: true,
    recording_estimate_ms: 62000,
  };
  const view = render(
    <QueryClientProvider client={new QueryClient()}>
      <SessionInfo session={session} name="博主" />
    </QueryClientProvider>,
  );
  expect(screen.getByText("直播状态待确认 · 媒体接收停滞")).toBeVisible();
  expect(screen.getByText("00:00:50")).toBeVisible();
  expect(matchesLiveSession(session, "直播状态待确认 媒体接收停滞 00:00:50")).toBe(true);
  expect(matchesLiveSession(session, "录制中")).toBe(false);
  expect(matchesLiveSession(session, "00:01:02")).toBe(false);
  view.rerender(
    <SessionStatusBadge session={{ ...session, recording_validation_state: "PENDING" }} />,
  );
  expect(screen.getByText("直播状态待确认 · 媒体接收停滞")).toBeVisible();
  expect(screen.queryByText(/核验/)).toBeNull();
  expect(screen.queryByText(/录制继续|直播中但未录制/)).toBeNull();
});

it("封存未完成时说明本地流已保存", () => {
  render(
    <RecordingNotice
      session={{
        ...sample,
        session_state: "CLOSED",
        ended_at: "2026-12-19T15:19:36Z",
        recording_state: "INTERRUPTED",
        recording_validation_state: "PENDING",
      }}
      detail
    />,
  );
  expect(screen.getAllByText("本地流已保存，正在封存").length).toBeGreaterThan(0);
});

it("结束事件后完成可信尾片恢复的场次显示已恢复，不误报失败", () => {
  render(
    <SessionStatusBadge
      session={{
        ...sample,
        session_state: "CLOSED",
        ended_at: "2026-12-19T15:19:36Z",
        recording_state: "RECOVERED",
        recording_stop_reason: null,
      }}
    />,
  );
  expect(screen.queryByText(/录制或封存失败/)).toBeNull();
  expect(screen.getByText("已结束 · 已恢复")).toBeVisible();
});

it("手动停录只说明本场影响，聚焦可读，失焦关闭", async () => {
  const user = userEvent.setup();
  render(<RecordingNotice session={{ ...sample, recording_stop_reason: "MANUAL" }} detail />);
  expect(screen.queryByRole("alert")).toBeNull();
  await user.tab();
  const trigger = screen.getByRole("button", { name: "手动停录" });
  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAccessibleDescription(/已手动停止本场录制.*监控设置不变/);
  expect(screen.getByRole("tooltip")).not.toHaveTextContent(/累计自动重试/);
  await user.tab();
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("手停后出现故障仍显示失败，不误报停录完成", () => {
  render(
    <RecordingNotice
      session={{ ...sample, recording_state: "FAILED", recording_stop_reason: "MANUAL" }}
      detail
    />,
  );
  expect(screen.getByRole("button", { name: "录制失败" })).toHaveAccessibleDescription(
    /已请求手动停录/,
  );
  expect(screen.queryByText(/已手动停止本场录制/)).toBeNull();
});

it("没有停录原因时不猜测，点按外部关闭，仅直播中未录制告警", async () => {
  const user = userEvent.setup();
  const session = {
    ...sample,
    recording_state: "NOT_RECORDED",
    recording_stop_reason: null,
    reconnect_attempt: 0,
  };
  const { rerender } = render(<RecordingNotice session={session} detail />);
  expect(screen.getByRole("alert")).toHaveTextContent(/^直播中但未录制$/);
  const trigger = screen.getByRole("button", { name: "未录制" });
  await user.pointer([{ keys: "[TouchA]", target: trigger }]);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/^直播中但未录制$/);
  await user.pointer([{ keys: "[TouchB]", target: document.body }]);
  expect(screen.queryByRole("tooltip")).toBeNull();
  rerender(<RecordingNotice session={{ ...session, platform_state: "OFFLINE" }} detail />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.getByText("未录制")).toBeVisible();
});

it.each([
  { platform_state: "UNKNOWN" as const },
  { session_state: "CLOSED" },
  { ended_at: sample.detected_at },
  { recording_state: "STARTING" },
  { recording_state: "STOPPING" },
])("平台未知、已结束或录制切换中不误报直播未录制 %o", (values) => {
  render(<RecordingNotice session={{ ...sample, ...values }} detail />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText(/直播中但未录制/)).toBeNull();
});

it("录制估算刷新时保持说明展开和键盘焦点，停止后撤下估算", async () => {
  const user = userEvent.setup();
  const session = {
    ...sample,
    recording_state: "RECORDING",
    reconnect_attempt: 0,
    recording_estimate_ms: 52000,
  };
  const { rerender } = render(<SessionInfo session={session} name="博主" detail />);
  expect(screen.getByText("发现")).toBeVisible();
  expect(screen.getByText("已录时长")).toBeVisible();
  await user.tab();
  const clock = screen.getByRole("button", { name: "00:00:52" });
  expect(clock).toHaveFocus();
  rerender(
    <SessionInfo
      session={{ ...session, recorded_ms: 55000, recording_estimate_ms: 57000 }}
      name="博主"
      detail
    />,
  );
  expect(screen.getByRole("tooltip")).toHaveTextContent("已确认 00:00:55");
  expect(clock).toHaveFocus();
  expect(clock).toHaveTextContent("00:00:55");
  rerender(<SessionInfo session={sample} name="博主" detail />);
  expect(screen.queryByRole("tooltip")).toBeNull();
  expect(screen.getByText("00:00:50")).toBeVisible();
});

function recording(confirmed: number, estimate: number | null) {
  return (
    <SessionInfo
      session={{
        ...sample,
        recording_state: "RECORDING",
        recorded_ms: confirmed,
        recording_elapsed_ms: confirmed,
        recording_elapsed_estimate_ms: estimate,
        recording_estimate_ms: estimate,
      }}
      name="博主"
      detail
    />
  );
}

it("确认值跃迁时立即对齐实际时长，随后保持逐秒估算", async () => {
  vi.useFakeTimers();
  try {
    const view = render(recording(183000, 198000));
    const clock = screen.getByRole("button", { name: "00:03:18" });
    let last = 18;
    let lastChange = 0;
    for (let ms = 100; ms <= 4000; ms += 100) {
      await act(() => vi.advanceTimersByTime(100));
      if (ms < 5000 && ms % 400 === 0) view.rerender(recording(183000, 198000 + ms));
      const current = Number(clock.textContent.slice(-2));
      if (last !== current) {
        expect(current).toBe(last + 1);
        expect(ms - lastChange).toBeGreaterThanOrEqual(900);
        lastChange = ms;
        last = current;
      }
      expect(ms - lastChange).toBeLessThan(1100);
    }
    expect(last).toBeGreaterThanOrEqual(21);
    view.rerender(recording(212999, 212999));
    expect(clock).toHaveTextContent("00:03:32");
    await act(() => vi.advanceTimersByTime(1000));
    expect(clock).toHaveTextContent("00:03:33");
  } finally {
    vi.useRealTimers();
  }
});

it("重连后已录时长只估算媒体尾片，时间轴的累计间隔单列", () => {
  const session = {
    ...sample,
    recording_state: "RECORDING",
    recorded_ms: 300135,
    recording_estimate_ms: 318120,
    recording_elapsed_ms: 363640,
    recording_elapsed_estimate_ms: 381625,
  };
  const view = render(<DetailSession session={session} />);
  expect(screen.getByRole("button", { name: "00:05:18" })).toHaveTextContent("约00:05:18");
  expect(screen.getByText("已确认 00:05:00.135")).toBeInTheDocument();
  expect(screen.queryByText("已确认时间轴跨度")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "录制诊断" }));
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByText("已确认时间轴跨度")).toBeVisible();
  expect(screen.getByText("00:06:03.640")).toBeVisible();
  expect(screen.queryByText("00:06:21")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  // 轮询跨过断流重连，下一运行没有媒体估值时不得沿用上一运行的估值。
  view.rerender(
    <SessionInfo
      session={{ ...session, reconnect_attempt: 3, recording_estimate_ms: null }}
      name="博主"
      detail
    />,
  );
  expect(screen.getByRole("button", { name: "00:05:00" })).toHaveTextContent(/^00:05:00$/);
});

it.each(["bilibili", "douyin"] as const)("%s 封存后详情和列表均排除续录间隔", (platform) => {
  const session = {
    ...sample,
    session_state: "CLOSED",
    platform,
    recorded_ms: 681953,
    recording_elapsed_ms: 690286,
    recording_stop_reason: "STREAM_ENDED" as const,
  };
  const view = render(<DetailSession session={session} />);
  expect(screen.getByTitle("00:11:21.953")).toHaveTextContent("00:11:21");
  expect(screen.queryByText("时间轴跨度")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "录制诊断" }));
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByText("时间轴跨度")).toBeVisible();
  expect(screen.getByText("00:11:30.286")).toBeVisible();
  expect(screen.getByRole("dialog")).toHaveTextContent("00:11:21.953");
  expect(screen.queryByText("指标说明")).toBeNull();
  view.rerender(
    <QueryClientProvider client={new QueryClient()}>
      <SessionInfo session={session} name="博主" />
    </QueryClientProvider>,
  );
  expect(screen.getByTitle("00:11:21.953")).toHaveTextContent("00:11:21");
  expect(screen.queryByText(/00:11:30/)).toBeNull();
});

it("首片迟到和 04:07 冻结后恢复，下一次轮询不会整批跳秒", async () => {
  vi.useFakeTimers();
  try {
    const view = render(recording(0, null));
    await act(() => vi.advanceTimersByTime(25000));
    view.rerender(recording(0, 6068));
    expect(screen.getByText("00:00:00")).toBeVisible();
    await act(() => vi.advanceTimersByTime(1000));
    expect(screen.getByText("00:00:01")).toBeVisible();
    view.unmount();
    const resumed = render(recording(212000, 247000));
    resumed.rerender(recording(212000, null));
    await act(() => vi.advanceTimersByTime(17000));
    resumed.rerender(recording(242000, 264000));
    expect(screen.getByText("00:04:07")).toBeVisible();
    await act(() => vi.advanceTimersByTime(1000));
    expect(screen.getByText("00:04:08")).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it("相同估值不能续期，心跳缺失立即冻结，恢复后仍受确认值加 35 秒限制", async () => {
  vi.useFakeTimers();
  try {
    const view = render(recording(50000, 52000));
    await act(() => vi.advanceTimersByTime(5000));
    view.rerender(recording(51000, 52000));
    await act(() => vi.advanceTimersByTime(9000));
    expect(screen.getByText("00:01:02")).toBeVisible();
    view.rerender(recording(51000, 64000));
    await act(() => vi.advanceTimersByTime(1500));
    view.rerender(recording(51000, null));
    const frozen = view.container.textContent;
    await act(() => vi.advanceTimersByTime(12000));
    expect(view.container.textContent).toBe(frozen);
    view.rerender(recording(51000, 85000));
    await act(() => vi.advanceTimersByTime(12000));
    expect(screen.queryByText("00:01:26")).toBeNull();
    view.unmount();
    render(recording(51000, 85000));
    await act(() => vi.advanceTimersByTime(12000));
    expect(screen.getByText("00:01:26")).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it.each(["FAILED", "PARTIAL_SUCCESS", "RUNNING", "PROCESSING"])(
  "页头隐藏 AI 状态 %s 和超限延迟，保留录制信息",
  (state) => {
    const session = {
      ...sample,
      recording_state: "RECORDING",
      reconnect_attempt: 0,
      lag_ms: 90000,
      ai_state: "SUCCESS",
    };
    const view = render(
      <>
        <SessionStatusBadge session={session} />
        <SessionInfo session={session} name="博主" detail />
      </>,
    );
    expect(screen.queryByText(/延迟|AI/)).toBeNull();
    expect(screen.getByText("直播中 · 录制中")).toBeVisible();
    expect(screen.queryByText("录制中")).toBeNull();
    view.rerender(
      <SessionInfo session={{ ...session, lag_ms: 93000, ai_state: state }} name="博主" detail />,
    );
    expect(screen.queryByText(/延迟|AI/)).toBeNull();
    expect(screen.getByText("已录时长")).toBeVisible();
  },
);

it("正常结束只保留时间范围和已录时长，跨日保留结束日期", () => {
  const session = {
    ...sample,
    session_state: "CLOSED",
    started_at: "2026-12-18T15:30:00Z",
    ended_at: "2026-12-18T16:10:00Z",
    recording_stop_reason: "STREAM_ENDED" as const,
    lag_ms: 95000,
    ai_state: "SUCCESS",
  };
  const view = render(<SessionInfo session={session} name="博主" detail />);
  expect(view.container).toHaveTextContent(
    "博主开播2026/12/18 23:30:00→确认结束19 00:10:00已录时长00:00:50",
  );
  expect(view.container.querySelector(".lucide-clock-3")).toBeInTheDocument();
  expect(view.container.querySelector(".lucide-timer")).toBeInTheDocument();
  expect(screen.queryByText(/已停止|AI|延迟/)).toBeNull();
  const manual = { ...session, recording_stop_reason: "MANUAL" as const };
  view.rerender(
    <>
      <SessionStatusBadge session={manual} />
      <SessionInfo session={manual} name="博主" detail />
    </>,
  );
  expect(screen.getByRole("button", { name: "已结束 · 手动停录" })).toBeVisible();
  expect(screen.queryByText("手动停录")).toBeNull();
});

it("直播心跳暂缺时冻结估算，确认值到达后立即对齐且切场重新计时", async () => {
  vi.useFakeTimers();
  try {
    const session = {
      ...sample,
      recording_state: "RECORDING",
      recorded_ms: 1441000,
      recording_elapsed_ms: 1441000,
      recording_elapsed_estimate_ms: 1476000,
      recording_estimate_ms: 1476000,
    };
    const view = render(<SessionInfo session={session} name="博主" detail />);
    expect(screen.getByText("00:24:36")).toBeVisible();
    view.rerender(
      <SessionInfo
        session={{ ...session, recording_estimate_ms: null, recording_elapsed_estimate_ms: null }}
        name="博主"
        detail
      />,
    );
    expect(screen.getByText("00:24:36")).toBeVisible();
    expect(screen.getByText("约")).toBeVisible();
    view.rerender(
      <SessionInfo
        session={{
          ...session,
          recorded_ms: 1478000,
          recording_estimate_ms: null,
          recording_elapsed_ms: 1478000,
          recording_elapsed_estimate_ms: null,
        }}
        name="博主"
        detail
      />,
    );
    expect(screen.getByText("00:24:38")).toBeVisible();
    await act(() => vi.advanceTimersByTime(1000));
    expect(screen.getByText("00:24:38")).toBeVisible();
    await act(() => vi.advanceTimersByTime(1000));
    expect(screen.getByText("00:24:38")).toBeVisible();
    expect(screen.queryByText("约")).toBeNull();
    view.rerender(
      <SessionInfo
        session={{
          ...session,
          id: "next",
          recorded_ms: 0,
          recording_estimate_ms: 2000,
          recording_elapsed_ms: 0,
          recording_elapsed_estimate_ms: 2000,
        }}
        name="博主"
        detail
      />,
    );
    expect(screen.getByText("00:00:02")).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it("媒体核验延期时单列原始采集跨度，首片尚未确认时不虚报实录时长", () => {
  const session = {
    ...sample,
    recording_state: "RECORDING",
    recording_validation_state: "PENDING" as const,
    recorded_ms: 14082,
    recording_elapsed_ms: 14082,
    recording_elapsed_estimate_ms: 125000,
  };
  const view = render(<DetailSession session={session} />);
  expect(screen.getByText("00:00:14")).toBeVisible();
  expect(screen.queryByText("采集跨度")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "录制诊断" }));
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByText("采集跨度")).toBeVisible();
  expect(screen.getByText("约00:02:05")).toBeVisible();
  view.rerender(
    <DetailSession session={{ ...session, recorded_ms: 0, recording_elapsed_ms: 0 }} />,
  );
  expect(screen.getByText("已录时长").parentElement).toHaveTextContent("已录时长—");
  expect(screen.getByText("约00:02:05")).toBeVisible();
});

it("仅详情展示录制质量，跨运行接收间隔不折算成漏录", () => {
  const quality: ApiSchemas["RecordingQuality"] = {
    runs: 2,
    last_protocol: "FLV",
    first_media_ms: 3071,
    dns_failed_candidates: 1,
    hls_stalls: 1,
    longest_receipt_interval_ms: 14164,
    last_recovery_ms: 1642,
    verified_gap_count: 0,
    verified_gap_ms: 0,
    incomplete: true,
  };
  const session = { ...sample, recording_quality: quality };
  const view = render(<DetailSession session={session} />);
  expect(screen.queryByText(/最近使用 FLV/)).toBeNull();
  expect(screen.queryByText(/录像有/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "录制诊断" }));
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByRole("dialog", { name: "录制诊断" })).toHaveTextContent(
    "2 次运行 · 最近使用 FLV",
  );
  expect(screen.getByText("14.164 秒")).toBeInTheDocument();
  expect(screen.getByText("1.642 秒")).toBeInTheDocument();
  expect(screen.getByText("暂无已确认缺口")).toBeInTheDocument();
  expect(screen.getByText(/整场直播是否有漏录/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  view.rerender(
    <DetailSession
      session={{
        ...session,
        recording_quality: { ...quality, verified_gap_count: 1, verified_gap_ms: 3000 },
      }}
    />,
  );
  expect(screen.queryByText(/录像有/)).toBeNull();
  fireEvent.click(screen.getByText("录制诊断"));
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByText(/已确认 1 处缺失/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  expect(screen.queryByText("FLV 候选 DNS 失败")).toBeNull();
  view.rerender(
    <QueryClientProvider client={new QueryClient()}>
      <SessionInfo session={session} name="博主" />
    </QueryClientProvider>,
  );
  expect(screen.queryByText(/录制诊断/)).toBeNull();
});

it("单列已核验片内缺口扣除后的录像时长，不按收包间隔推算", () => {
  render(
    <DetailSession
      session={{
        ...sample,
        session_state: "CLOSED",
        recording_state: "STOPPED",
        recorded_ms: 527253,
        recording_quality: {
          runs: 1,
          last_protocol: "FLV",
          first_media_ms: 2343,
          dns_failed_candidates: 0,
          hls_stalls: 0,
          longest_receipt_interval_ms: 2454,
          last_recovery_ms: 2453,
          verified_gap_count: 4,
          verified_gap_ms: 92404,
          video_without_gaps_ms: 434849,
          incomplete: false,
        },
      }}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "录制诊断" }));
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByText("00:08:47.253")).toBeVisible();
  expect(screen.getByText("扣除片内缺口后")).toBeVisible();
  expect(screen.getByText("00:07:14.849")).toBeVisible();
  expect(screen.getByText("已确认 4 处缺失 · 共 92.404 秒")).toBeVisible();
});

it("平台状态未知且录像中断时明确待确认，避免误认主播仍在播", () => {
  render(
    <SessionStatusBadge
      session={{ ...sample, platform_state: "UNKNOWN", recording_state: "INTERRUPTED" }}
    />,
  );
  expect(screen.getByText("直播状态待确认 · 录制中断")).toBeVisible();
});

it("诊断复制使用完整场次编号和最新核验结果，Esc 返回入口", async () => {
  const user = userEvent.setup();
  const quality: ApiSchemas["RecordingQuality"] = {
    runs: 1,
    last_protocol: "HLS",
    first_media_ms: 1200,
    dns_failed_candidates: 0,
    hls_stalls: 1,
    longest_receipt_interval_ms: null,
    last_recovery_ms: null,
    verified_gap_count: 0,
    verified_gap_ms: 0,
    incomplete: false,
  };
  const detail = (q: typeof quality) => (
    <DetailSession session={{ ...sample, recording_quality: q }} />
  );
  const view = render(detail(quality));
  const trigger = screen.getByRole("button", { name: "录制诊断" });
  await user.click(trigger);
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByText("已核验范围内未发现缺口")).toBeVisible();
  expect(screen.queryByText("指标说明")).toBeNull();
  const heading = screen.getByRole("heading", { name: "录制诊断" });
  const copyId = screen.getByRole("button", { name: "复制场次编号" });
  expect(heading.parentElement).toContainElement(copyId);
  expect(heading.parentElement?.querySelector("p")).toHaveClass("sr-only");
  await user.click(copyId);
  expect(await navigator.clipboard.readText()).toBe(sample.id);
  view.rerender(
    detail({ ...quality, verified_gap_count: 2, verified_gap_ms: 3750, incomplete: true }),
  );
  expect(screen.queryByText("指标说明")).toBeNull();
  await user.click(screen.getByRole("button", { name: "复制诊断信息" }));
  const copied = await navigator.clipboard.readText();
  expect(copied).toContain("已确认 2 处缺失 · 共 3.750 秒");
  expect(copied).toContain("整场直播的漏录总时长仍无法确定");
  expect(copied).toContain("最近一次恢复耗时 暂无记录");
  expect(screen.getByText("已复制")).toBeVisible();
  await user.keyboard("{Escape}");
  expect(trigger).toHaveFocus();
});

it("仅有停录和分片复核信息时也能打开诊断并复制，页头不重复原因和次数", async () => {
  const user = userEvent.setup();
  const session = {
    ...sample,
    session_state: "CLOSED",
    recording_state: "INTERRUPTED",
    recording_stop_reason: "FAILURE" as const,
    recording_validation_state: "PARTIAL" as const,
  };
  render(
    <>
      <SessionStatusBadge session={session} />
      <DetailSession session={session} />
    </>,
  );
  await user.hover(screen.getByText("已结束 · 录制中断"));
  expect(screen.queryByText(/录制或封存失败|分片待复核|累计自动重试/)).toBeNull();
  await user.click(screen.getByRole("button", { name: "录制诊断" }));
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByText("录制流程异常结束")).toBeVisible();
  expect(screen.getByText("历史运行未保存终止异常详情")).toBeVisible();
  expect(screen.getByText("已独立核验")).toBeVisible();
  expect(screen.getByText("部分分片待复核")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "复制诊断信息" }));
  const copied = await navigator.clipboard.readText();
  expect(copied).toContain("累计自动重试 2 次");
  expect(copied).toContain("临时直播分片 部分分片待复核");
  expect(copied).toContain("录制流程异常结束");
});

it("正式录像缺口扫描已完成时，临时分片待复核不覆盖已核验的缺口结论", async () => {
  const user = userEvent.setup();
  const session = {
    ...sample,
    recording_state: "INTERRUPTED",
    recording_stop_reason: "FAILURE" as const,
    recording_validation_state: "PARTIAL" as const,
    recorded_ms: 3024189,
    recording_elapsed_ms: 3024205,
    recording_quality: {
      runs: 1,
      last_protocol: "FLV" as const,
      first_media_ms: 1082,
      dns_failed_candidates: 5,
      hls_stalls: 0,
      longest_receipt_interval_ms: null,
      last_recovery_ms: null,
      verified_gap_count: 0,
      verified_gap_ms: 0,
      incomplete: false,
      last_candidate_failure: "FLV:IPC_TIMEOUT",
    },
  };
  const view = render(<DetailSession session={session} gapPending />);
  await user.click(screen.getByRole("button", { name: "录制诊断" }));
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByText("已核验范围内未发现缺口")).toBeVisible();
  expect(screen.getByText("已独立核验")).toBeVisible();
  expect(screen.getByText("部分分片待复核")).toBeVisible();
  expect(screen.getByText("已保存的录像已完成缺口检查。未录到的直播内容无法核对。")).toBeVisible();
  expect(screen.getByText("已独立核验")).toHaveClass("text-success");
  expect(screen.getByText("部分分片待复核")).toHaveClass("text-warning");
  expect(screen.getAllByText("暂无记录")).toHaveLength(2);
  expect(screen.getByText("0 次")).toBeVisible();
  expect(screen.queryByText("暂无已确认缺口")).toBeNull();
  await user.click(screen.getByRole("button", { name: "复制诊断信息" }));
  const copied = await navigator.clipboard.readText();
  expect(copied).toContain("已核验范围内未发现缺口");
  expect(copied).toContain("正式录像文件 已独立核验");
  expect(copied).toContain("临时直播分片 部分分片待复核");
  expect(screen.getByText("FLV 本地媒体出口通信超时（IPC_TIMEOUT）")).toBeVisible();
  expect(copied).toContain("最后一次取流失败 FLV 本地媒体出口通信超时（IPC_TIMEOUT）");
  view.rerender(
    <DetailSession
      session={{
        ...session,
        recording_quality: {
          ...session.recording_quality,
          stop_error: { stage: "CAPTURE", exception_type: "OSError", errno: 5, errno_name: "EIO" },
        },
      }}
      gapPending
    />,
  );
  expect(screen.getByText("录制采集 · OSError · EIO / errno 5")).toBeVisible();
  expect(screen.queryByText("历史运行未保存终止异常详情")).toBeNull();
});

it.each(["OperationalError", "RecordingDatabaseBusy"])(
  "录制诊断与复制都说明时长差异和数据库错误 %s",
  async (kind) => {
    const user = userEvent.setup();
    render(
      <DetailSession
        session={{
          ...sample,
          session_state: "CLOSED",
          platform_state: "OFFLINE",
          recording_state: "INTERRUPTED",
          recording_stop_reason: "FAILURE",
          recorded_ms: 1219255,
          recording_elapsed_ms: 1315133,
          recording_quality: {
            runs: 6,
            last_protocol: "FLV",
            first_media_ms: 728,
            dns_failed_candidates: 0,
            hls_stalls: 0,
            longest_receipt_interval_ms: 59068,
            last_recovery_ms: 16074,
            incomplete: true,
            verified_gap_count: 5,
            verified_gap_ms: 43364,
            stop_error: { stage: "CAPTURE", exception_type: kind },
          },
        }}
      />,
    );
    await user.click(screen.getByRole("button", { name: "录制诊断" }));
    fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("00:20:19.255");
    expect(dialog).toHaveTextContent("00:21:55.133");
    expect(dialog).toHaveTextContent("43.364 秒");
    expect(dialog).toHaveTextContent("录制采集 · 数据库");
    expect(dialog).toHaveTextContent("片段之间的空档");
    await user.click(screen.getByRole("button", { name: "复制诊断信息" }));
    const copy = await navigator.clipboard.readText();
    expect(copy).toContain("片段之间的空档");
    expect(copy).toContain(kind);
  },
);

it("录制诊断各区块使用同一卡片样式，标题位于卡片内", async () => {
  const user = userEvent.setup();
  const session = {
    ...sample,
    session_state: "CLOSED" as const,
    recording_state: "STOPPED" as const,
    recording_stop_reason: "FAILURE" as const,
    recorded_ms: 602048,
    recording_elapsed_ms: 740760,
    recording_quality: {
      runs: 5,
      last_protocol: "FLV" as const,
      first_media_ms: 2213,
      dns_failed_candidates: 0,
      hls_stalls: 0,
      longest_receipt_interval_ms: null,
      last_recovery_ms: null,
      verified_gap_count: 5,
      verified_gap_ms: 42450,
      incomplete: true,
    },
  };
  render(<DetailSession session={session} />);
  await user.click(screen.getByRole("button", { name: "录制诊断" }));
  fireEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  const dialog = screen.getByRole("dialog", { name: "录制诊断" });
  const cards = [...dialog.querySelectorAll(".surface-panel")];
  expect(cards.length).toBeGreaterThanOrEqual(5);
  for (const title of ["时长", "录制结果与核验", "连接与取流", "续录与恢复"]) {
    const heading = screen.getByRole("heading", { name: title });
    expect(heading.closest(".surface-panel")).not.toBeNull();
    expect(cards).toContain(heading.closest(".surface-panel"));
  }
  expect(screen.getByText("已确认 5 处缺失 · 共 42.450 秒").closest(".surface-panel")).toHaveClass(
    "surface-panel",
  );
  expect(screen.queryByText("已登记媒体覆盖率")).toBeNull();
});

it("录制过程分开重试、候选失败、恢复和停录，文件页只展示可核对的清单数据", async () => {
  const user = userEvent.setup();
  const s: ApiSchemas["LiveSession"] = {
    ...sample,
    session_state: "CLOSED",
    ended_at: "2026-12-18T01:00:00Z",
    recording_stop_reason: "OFFLINE",
    recording_runs: [
      {
        run_no: 1,
        started_at: "2026-12-18T00:00:03Z",
        first_at: "2026-12-18T00:00:04Z",
        ended_at: "2026-12-18T00:00:12Z",
        archive: "PARTIAL",
        retired: false,
        stop_reason: "NETWORK",
        candidate_failure: "FLV:DNS_NAME_NOT_FOUND",
        ts_bytes: 0,
        ts_count: 0,
      },
      {
        run_no: 2,
        started_at: "2026-12-18T00:00:30Z",
        first_at: "2026-12-18T00:00:34Z",
        ended_at: "2026-12-18T00:59:58Z",
        archive: "FINAL",
        retired: false,
        stop_reason: "OFFLINE",
        mkv_count: 2,
        mkv_bytes: 4096,
      },
    ],
  };
  render(<RecordingDiagnostics session={s} gapPending={false} playback={{ failed: true }} />);
  await user.click(screen.getByRole("button", { name: "录制诊断" }));
  expect(screen.getByRole("tab", { name: "录制过程" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText("回放索引读取失败")).toBeVisible();
  expect(screen.getByRole("list", { name: "录制过程时间线" }).closest("details")).toBeNull();
  expect(screen.getByRole("heading", { name: "各环节状态" })).toBeVisible();
  expect(screen.getAllByText(/第 2 次运行已收到媒体/)[0]).toBeVisible();
  expect(screen.getByText("回放索引读取失败")).toBeVisible();
  expect(screen.getByText("停录时检测到平台未开播")).toBeVisible();
  await user.click(screen.getByLabelText("只看异常与恢复"));
  expect(screen.queryByText("平台开播")).toBeNull();
  expect(screen.getByText("续录收到媒体")).toBeVisible();
  await user.click(screen.getByText("查看本次异常记录"));
  expect(screen.getByText(/DNS_NAME_NOT_FOUND/)).toBeVisible();
  await user.click(screen.getByRole("tab", { name: "文件与清理" }));
  expect(screen.getByText("部分记录 0 B")).toBeVisible();
  expect(screen.getByText("部分记录 4.0 KiB")).toBeVisible();
  expect(screen.getByText("大小未记录")).toBeVisible();
  expect(screen.queryByRole("button", { name: /删除|立即清理/ })).toBeNull();
  await user.click(screen.getByRole("button", { name: "复制诊断信息" }));
  const copy = await navigator.clipboard.readText();
  expect(copy).toContain("DNS_NAME_NOT_FOUND");
  expect(copy).toContain("TS 临时分片 部分记录 0 B");
  expect(copy.indexOf("收到首份媒体")).toBeLessThan(copy.indexOf("续录收到媒体"));
});

it("按当前运行收件和同代租约显示健康状态，过期、停滞和恢复分别判断", () => {
  const current: ApiSchemas["LiveSession"] = {
    ...sample,
    recording_state: "RECORDING",
    recording_stop_reason: null,
    recording_sampled_at: "2026-12-18T00:02:00Z",
    recording_lease_valid: true,
    recording_runs: [
      {
        run_no: 3,
        started_at: sample.detected_at,
        last_at: "2026-12-18T00:01:00Z",
        stalled_at: "2026-12-18T00:01:15Z",
        archive: "UNKNOWN",
        retired: false,
      },
    ],
  };
  const view = render(<RecordingDiagnostics session={current} gapPending={false} />);
  fireEvent.click(screen.getByRole("button", { name: "录制诊断" }));
  expect(screen.getByRole("status", { name: "录制健康" })).toHaveTextContent("进度待核对");
  view.rerender(
    <RecordingDiagnostics
      session={{ ...current, recording_input_stalled: true }}
      gapPending={false}
    />,
  );
  expect(screen.getByRole("status", { name: "录制健康" })).toHaveTextContent("媒体接收停滞");
  view.rerender(
    <RecordingDiagnostics
      session={{ ...current, recording_lease_valid: false }}
      gapPending={false}
    />,
  );
  expect(screen.getByRole("status", { name: "录制健康" })).toHaveTextContent("录制租约失效");
  const recovered = {
    ...current,
    recording_runs:
      current.recording_runs?.map((r) => ({ ...r, recovered_at: "2026-12-18T00:01:57Z" })) ?? [],
  };
  view.rerender(<RecordingDiagnostics session={recovered} gapPending={false} />);
  expect(screen.getByText("最近收到媒体距采样 3 秒 · 租约有效")).toBeVisible();
  expect(screen.getByText(/随后重连成功/)).toBeVisible();
  view.rerender(
    <RecordingDiagnostics session={recovered} gapPending={false} playback={{ stale: true }} />,
  );
  expect(screen.getByRole("status", { name: "录制健康" })).toHaveTextContent("诊断更新失败");
});

it("清理页区分共享保护和已核对的实收，不提供整场删除操作", async () => {
  const user = userEvent.setup();
  const props = {
    ...sample,
    session_state: "CLOSED" as const,
    recording_cleanup_blocks: ["有其他媒体引用同一文件"],
  };
  const view = render(<RecordingDiagnostics session={props} gapPending={false} />);
  await user.click(screen.getByRole("button", { name: "录制诊断" }));
  await user.click(screen.getByRole("tab", { name: "文件与清理" }));
  expect(screen.getByText(/有其他媒体引用同一文件/)).toBeVisible();
  expect(screen.queryByText("已完成副本回收")).toBeNull();
  view.rerender(
    <RecordingDiagnostics
      session={{ ...props, recording_cleanup_blocks: [], recording_reclaimed_bytes: 4096 }}
      gapPending={false}
    />,
  );
  expect(screen.getByText(/已删除的副本合计 4.0 KiB/)).toBeVisible();
  expect(screen.queryByRole("button", { name: /删除|立即清理/ })).toBeNull();
});

it.each(["douyin", "bilibili"] as const)(
  "%s 录制诊断只在录制流程进行中转动，关场后的待复核标记不会重新触发加载",
  (platform) => {
    const current = { ...sample, id: "spinner-" + platform, platform, recording_stop_reason: null };
    const view = render(<RecordingDiagnostics session={current} gapPending={false} />);
    for (const state of ["STARTING", "RECORDING", "RETRY_WAIT", "RECONNECT_WAIT", "STOPPING"]) {
      view.rerender(
        <RecordingDiagnostics
          session={{ ...current, recording_state: state }}
          gapPending={false}
        />,
      );
      expect(screen.getByTestId("diagnostics-active")).toBeVisible();
    }
    const closed = {
      ...current,
      session_state: "CLOSED",
      platform_state: "OFFLINE" as const,
      ended_at: "2026-12-18T01:18:00Z",
    };
    for (const [state, validation, gapPending] of [
      ["STOPPED", null, true],
      ["STOPPED", "PENDING", false],
      ["INTERRUPTED", "PENDING", true],
      ["RECOVERED", "PARTIAL", true],
    ] as const) {
      view.rerender(
        <RecordingDiagnostics
          session={{ ...closed, recording_state: state, recording_validation_state: validation }}
          gapPending={gapPending}
        />,
      );
      expect(screen.queryByTestId("diagnostics-active")).toBeNull();
      expect(screen.getByRole("button", { name: "录制诊断" })).toBeEnabled();
    }
    expect(screen.getByTestId("diagnostics-error")).toBeVisible();
  },
);

it("下播封存失败与独立恢复分阶段提示，保留原错误和清理保护", async () => {
  const user = userEvent.setup();
  const run: ApiSchemas["RecordingRunTrace"] = {
    run_no: 1,
    started_at: sample.detected_at,
    ended_at: "2026-12-18T01:17:00Z",
    archive: "PENDING",
    retired: false,
    stop_reason: "FAILURE",
    stop_error: {
      stage: "FINALIZE",
      exception_type: "FlvContinuityError",
      ffmpeg_error_code: "EARLY_EXIT",
    },
  };
  const failed: ApiSchemas["LiveSession"] = {
    ...sample,
    ended_at: "2026-12-18T01:18:00Z",
    session_state: "CLOSED",
    platform_state: "OFFLINE",
    recording_state: "INTERRUPTED",
    recording_stop_reason: "FAILURE",
    recording_validation_state: "PENDING",
    recorded_ms: 0,
    recording_runs: [run],
  };
  const view = render(
    <RecordingDiagnostics
      session={failed}
      gapPending={true}
      playback={{ index: { session_id: sample.id, items: [] } }}
    />,
  );
  await user.click(screen.getByRole("button", { name: "录制诊断" }));
  expect(screen.getByText("已结束 · 录像封存失败")).toBeVisible();
  expect(screen.getByText("封存失败，尚无可播放片段")).toBeVisible();
  expect(screen.queryByText("本地流已保存，正在封存")).toBeNull();
  view.rerender(
    <RecordingDiagnostics
      session={{
        ...failed,
        recording_state: "RECOVERED",
        recording_stop_reason: null,
        recording_validation_state: "PARTIAL",
        recorded_ms: 4538426,
        recording_runs: [
          {
            ...run,
            archive: "PARTIAL",
            mkv_count: 76,
            first_registered_at: "2026-12-18T01:25:00Z",
          },
        ],
      }}
      gapPending={true}
      playback={{
        index: {
          session_id: sample.id,
          items: [{ kind: "VIDEO", segment_id: "one", start_ms: 0, end_ms: 60000 }],
        },
      }}
    />,
  );
  expect(screen.getByRole("heading", { name: "已下播 · 有回放" })).toBeVisible();
  expect(screen.queryByText("已结束 · 录像已恢复")).toBeNull();
  expect(screen.getByText("已索引 1 段录像")).toBeVisible();
  expect(screen.getByRole("list", { name: "录制过程时间线" }).closest("details")).toBeNull();
  expect(screen.getByRole("heading", { name: "各环节状态" })).toBeVisible();
  expect(screen.getByText("恢复录像登记")).toBeVisible();
  expect(screen.getByText("已索引 1 段录像")).toBeVisible();
  expect(screen.queryByTestId("diagnostics-active")).toBeNull();
  expect(screen.getByText("已恢复 76 片，临时分片待复核")).toBeVisible();
  expect(screen.getByText(/受保护 · 未启用自动回收/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "复制诊断信息" }));
  const copy = await navigator.clipboard.readText();
  expect(copy).toContain("已下播 · 有回放");
  expect(copy).toContain("恢复录像登记");
  expect(copy).toContain("另有处理器记录（FFmpeg EARLY_EXIT）");
  expect(copy).toContain("FlvContinuityError");
});

it.each(["douyin", "bilibili"] as const)(
  "%s 正常下播后独立登记与正常封存共用场次状态，播放结论只看同场索引",
  (platform) => {
    const closed: ApiSchemas["LiveSession"] = {
      ...sample,
      platform,
      platform_state: "OFFLINE",
      session_state: "CLOSED",
      ended_at: "2026-12-18T01:18:00Z",
      recording_state: "RECOVERED",
      recording_stop_reason: null,
      recording_validation_state: "PARTIAL",
    };
    const view = render(<SessionStatusBadge session={closed} inLink />);
    expect(screen.getByText("已结束")).toBeVisible();
    expect(matchesLiveSession(closed, "已下播 已录制")).toBe(true);
    expect(matchesLiveSession(closed, "录制中断")).toBe(false);
    view.rerender(<SessionStatusBadge session={closed} />);
    expect(screen.getByText("已结束")).toBeVisible();
    const index: ApiSchemas["LivePlayback"] = {
      session_id: closed.id,
      items: [{ kind: "VIDEO", segment_id: "v", start_ms: 0, end_ms: 50000 }],
    };
    for (const session of [
      closed,
      { ...closed, recording_state: "STOPPED", recording_stop_reason: "OFFLINE" as const },
    ]) {
      expect(processData(session, { index }).status).toBe("已下播 · 有回放");
      expect(processData(session, { index, stale: true }).status).toBe("已下播 · 回放待确认");
      expect(processData(session, { index, failed: true }).status).toBe(
        "已下播 · 回放索引读取失败",
      );
      expect(processData(session, { index: { ...index, session_id: "other" } }).status).toBe(
        "已下播 · 回放待确认",
      );
      expect(processData(session, { index: { ...index, items: [] } }).status).toBe(
        "已下播 · 暂无可播放片段",
      );
      expect(
        processData(session, {
          index: {
            ...index,
            items: [
              ...index.items,
              { kind: "UNAVAILABLE", segment_id: null, start_ms: 50000, end_ms: 52000 },
            ],
          },
        }).status,
      ).toBe("已下播 · 部分录像不可用");
    }
    view.rerender(
      <SessionStatusBadge
        session={{
          ...closed,
          session_state: "SUSPECT_END",
          ended_at: null,
          recording_state: "INTERRUPTED",
          recording_stop_reason: "FAILURE",
          recording_validation_state: "PENDING",
        }}
      />,
    );
    expect(screen.getByText("等待下播确认 · 录像待核查")).toBeVisible();
    view.rerender(
      <SessionStatusBadge
        session={{ ...closed, recording_state: "INTERRUPTED", recording_stop_reason: "NETWORK" }}
      />,
    );
    expect(screen.getByText("已结束 · 录制中断")).toBeVisible();
  },
);
