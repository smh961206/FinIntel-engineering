import { render, screen } from "@testing-library/react";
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
it("直播中未录制显示原因和次数，恢复后撤下提醒", () => {
  const { rerender } = render(<RecordingNotice session={sample} detail />);
  expect(screen.getByRole("alert")).toHaveTextContent(
    "直播中但未录制 · 媒体连接中断 · 自动重连 2/3",
  );
  rerender(
    <RecordingNotice
      session={{ ...sample, recording_state: "RECORDING", recording_stop_reason: null }}
      detail
    />,
  );
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent("自动重连 2/3");
});
it("区分手动停录、已下播和未录制", () => {
  const { rerender } = render(
    <RecordingNotice session={{ ...sample, recording_stop_reason: "MANUAL" }} detail />,
  );
  expect(screen.queryByRole("alert")).toBeNull();
  rerender(<RecordingNotice session={{ ...sample, platform_state: "OFFLINE" }} />);
  expect(screen.queryByText("直播中但未录制")).toBeNull();
  rerender(
    <RecordingNotice
      session={{ ...sample, recording_state: "NOT_RECORDED", recording_stop_reason: null }}
    />,
  );
  expect(screen.getByText("直播中但未录制")).toBeVisible();
});
