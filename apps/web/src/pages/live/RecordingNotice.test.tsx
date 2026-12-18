import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SessionInfo } from "./SessionInfo";
import { it, expect } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { RecordingNotice } from "./RecordingNotice";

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

it("直播中未录制可悬停查看原因和次数，恢复后不再提示旧原因", async () => {
  const user = userEvent.setup();
  const { rerender } = render(<RecordingNotice session={sample} detail />);
  expect(screen.getByRole("alert")).toHaveTextContent("直播中但未录制，媒体连接中断，自动重连 2/3");
  expect(screen.queryByRole("tooltip")).toBeNull();
  const trigger = screen.getByRole("button", { name: /已停止/ });
  await user.hover(trigger);
  expect(screen.getByRole("tooltip")).toHaveTextContent(
    /直播中但未录制.*媒体连接中断.*自动重连 2\/3/,
  );
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("tooltip")).toBeNull();
  await user.click(trigger);
  rerender(<RecordingNotice session={{ ...sample, recording_state: "RECORDING" }} detail />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent("自动重连 2/3");
  expect(screen.getByRole("tooltip")).toHaveTextContent("自动重连 2/3");
  expect(screen.queryByText(/媒体连接中断/)).toBeNull();
  await user.unhover(trigger);
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("手动停录只说明本场影响，聚焦可读，失焦关闭", async () => {
  const user = userEvent.setup();
  render(<RecordingNotice session={{ ...sample, recording_stop_reason: "MANUAL" }} detail />);
  expect(screen.queryByRole("alert")).toBeNull();
  await user.tab();
  const trigger = screen.getByRole("button", { name: "手动停录" });
  expect(trigger).toHaveFocus();
  expect(trigger).toHaveAccessibleDescription(/已手动停止本场录制.*监控设置不变/);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/自动重连 2\/3/);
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
  expect(clock).toHaveTextContent("00:00:57");
  rerender(<SessionInfo session={sample} name="博主" detail />);
  expect(screen.queryByRole("tooltip")).toBeNull();
  expect(screen.getByText("00:00:50")).toBeVisible();
});

it("页头收起正常延迟和已完成的 AI，仅对超过目标上限的延迟提示", () => {
  const session = {
    ...sample,
    recording_state: "RECORDING",
    reconnect_attempt: 0,
    lag_ms: 90000,
    ai_state: "SUCCESS",
  };
  const view = render(<SessionInfo session={session} name="博主" detail />);
  expect(screen.queryByText(/延迟|AI/)).toBeNull();
  expect(screen.getByText("录制中")).toBeVisible();
  view.rerender(
    <SessionInfo session={{ ...session, lag_ms: 93000, ai_state: "FAILED" }} name="博主" detail />,
  );
  expect(screen.getByText("AI 处理失败")).toBeVisible();
  expect(screen.getByText("AI 延迟 93.0 秒")).toBeVisible();
});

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
  expect(view.container).toHaveTextContent("12/18 23:30– 12/19 00:10已录 00:00:50");
  expect(screen.queryByText(/已停止|AI|延迟/)).toBeNull();
  view.rerender(
    <SessionInfo session={{ ...session, recording_stop_reason: "MANUAL" }} name="博主" detail />,
  );
  expect(screen.getByRole("button", { name: "手动停录" })).toBeVisible();
});

it("直播心跳暂缺时保留估算，不倒退成上一批时长，切场后重新计时", () => {
  const session = {
    ...sample,
    recording_state: "RECORDING",
    recorded_ms: 1441000,
    recording_estimate_ms: 1476000,
  };
  const view = render(<SessionInfo session={session} name="博主" detail />);
  expect(screen.getByText("00:24:36")).toBeVisible();
  view.rerender(
    <SessionInfo session={{ ...session, recording_estimate_ms: null }} name="博主" detail />,
  );
  expect(screen.getByText("00:24:36")).toBeVisible();
  expect(screen.getByText("约")).toBeVisible();
  view.rerender(
    <SessionInfo
      session={{ ...session, recorded_ms: 1478000, recording_estimate_ms: null }}
      name="博主"
      detail
    />,
  );
  expect(screen.getByText("00:24:38")).toBeVisible();
  expect(screen.queryByText("约")).toBeNull();
  view.rerender(
    <SessionInfo
      session={{ ...session, id: "next", recorded_ms: 0, recording_estimate_ms: 2000 }}
      name="博主"
      detail
    />,
  );
  expect(screen.getByText("00:00:02")).toBeVisible();
});
