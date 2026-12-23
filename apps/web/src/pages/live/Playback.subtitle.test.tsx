import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { LiveWorkbench } from "./LiveWorkbench";

const session: ApiSchemas["LiveSession"] = {
  id: "subtitle-session",
  creator_id: "creator",
  content_id: "content",
  platform: "bilibili",
  platform_state: "OFFLINE",
  session_state: "CLOSED",
  recording_state: "STOPPED",
  ai_state: "IDLE",
  started_at: null,
  ended_at: null,
  recorded_ms: 15_000,
  lag_ms: null,
  revision: 1,
  detected_at: "2026-12-20T00:00:00Z",
};

const segment: ApiSchemas["TranscriptSegment"] = {
  id: "segment",
  part_no: 1,
  sequence_no: 0,
  start_ms: 1_000,
  end_ms: 9_000,
  precision: "SEGMENT",
  raw_version_id: "raw",
  corrected_version_id: null,
  anchor_id: "anchor",
  text: "第一句。第二句。",
  word_times: [
    { offset: 0, until: 1, start_ms: 1_000, end_ms: 1_800 },
    { offset: 4, until: 5, start_ms: 5_000, end_ms: 6_000 },
  ],
};

const playback: ApiSchemas["LivePlayback"] = {
  session_id: session.id,
  items: [
    { kind: "VIDEO", segment_id: "video", start_ms: 0, end_ms: 10_000 },
    { kind: "GAP", segment_id: null, start_ms: 10_000, end_ms: 12_000 },
    { kind: "VIDEO", segment_id: "next", start_ms: 12_000, end_ms: 15_000 },
  ],
};

it("按逐字稿句子与实际播放位置显示和切换视频字幕，进入录像缺口时隐藏", async () => {
  render(
    <MemoryRouter>
      <LiveWorkbench session={session} segments={[segment]} timeline={null} playback={playback} />
    </MemoryRouter>,
  );
  const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
  expect(screen.queryByRole("note", { name: "视频字幕" })).toBeNull();

  fireEvent.playing(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 2.5 } });
  expect(await screen.findByRole("note", { name: "视频字幕" })).toHaveTextContent(/^第一句。$/);

  fireEvent.timeUpdate(video, { target: { currentTime: 6 } });
  await waitFor(() =>
    expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent(/^第二句。$/),
  );

  fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
    target: { value: "11000" },
  });
  expect(screen.queryByRole("note", { name: "视频字幕" })).toBeNull();
});
