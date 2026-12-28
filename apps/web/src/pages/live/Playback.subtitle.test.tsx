import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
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

it("控制条自动隐藏时字幕下移，指针唤醒后回到控制条上方", () => {
  vi.useFakeTimers();
  try {
    render(
      <MemoryRouter>
        <LiveWorkbench session={session} segments={[segment]} timeline={null} playback={playback} />
      </MemoryRouter>,
    );
    const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
    fireEvent.playing(video);
    fireEvent.timeUpdate(video, { target: { currentTime: 2.5 } });
    const subtitle = screen.getByRole("note", { name: "视频字幕" });
    const wrapper = subtitle.parentElement;
    const rail = screen.getByRole("slider", { name: "会话回放位置" });
    const controls = rail.parentElement?.parentElement;
    expect(wrapper).toHaveClass("bottom-24");
    expect(controls).not.toHaveClass("opacity-0");

    act(() => {
      vi.advanceTimersByTime(2600);
    });
    expect(wrapper).toHaveClass("bottom-4");
    expect(wrapper).not.toHaveClass("bottom-24");
    expect(controls).toHaveClass("pointer-events-none", "opacity-0");

    fireEvent.waiting(video);
    fireEvent.playing(video);
    expect(controls).toHaveClass("opacity-0");
    expect(wrapper).toHaveClass("bottom-4");

    fireEvent.pointerMove(video, { pointerType: "mouse" });
    expect(wrapper).toHaveClass("bottom-24");
    expect(controls).not.toHaveClass("opacity-0");

    // 点击后原图标被替换。只有外框收到原生离开事件也要清除控制栏悬停状态。
    fireEvent.pointerOver(rail, { pointerType: "mouse" });
    const frame = video.closest(".player-frame");
    if (!frame) throw new Error("缺少播放器外框");
    fireEvent(frame, new PointerEvent("pointerleave", { pointerType: "mouse" }));
    expect(controls).toHaveClass("opacity-0");
    fireEvent.playing(video);
    expect(controls).toHaveClass("opacity-0");
  } finally {
    vi.useRealTimers();
  }
});

const revised = {
  ...segment,
  corrected_version_id: "revised",
  text: "校对甲。校对乙。",
  raw_text: segment.text,
  raw_word_times: segment.word_times ?? [],
};

function workbench(line: ApiSchemas["TranscriptSegment"]) {
  return (
    <MemoryRouter>
      <LiveWorkbench session={session} segments={[line]} timeline={null} playback={playback} />
    </MemoryRouter>
  );
}

it("已知校对首句晚于分片起点，未校时原稿不能抢在句首前闪现", () => {
  const input = {
    ...revised,
    start_ms: 13644,
    end_ms: 19000,
    text: "校对甲。",
    raw_text: "原稿甲。",
    word_times: [{ offset: 0, until: 1, start_ms: 15004, end_ms: 15500 }],
    raw_word_times: [],
  };
  render(
    <MemoryRouter>
      <LiveWorkbench
        session={session}
        segments={[input]}
        timeline={null}
        playback={{
          session_id: session.id,
          items: [{ kind: "VIDEO", segment_id: "video", start_ms: 0, end_ms: 20000 }],
        }}
      />
    </MemoryRouter>,
  );
  const video = screen.getByLabelText("录像播放器");
  const row = screen.getByRole("button", { name: "校对甲。" });
  fireEvent.playing(video);
  for (const currentTime of [13.644, 15.003]) {
    fireEvent.timeUpdate(video, { target: { currentTime } });
    expect(row).not.toHaveAttribute("data-playing-transcript");
    expect(screen.queryByRole("note", { name: "视频字幕" })).toBeNull();
  }
  fireEvent.timeUpdate(video, { target: { currentTime: 15.004 } });
  expect(row).toHaveAttribute("data-playing-transcript", "true");
  expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent("校对甲。");
});

it("播放中首次校对在原稿句界接入，暂停、回看和重新切换不固化旧字幕", () => {
  const view = render(workbench(segment));
  const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
  fireEvent.playing(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 2 } });
  const note = screen.getByRole("note", { name: "视频字幕" });
  expect(note).toHaveTextContent(/^第一句。$/);
  view.rerender(workbench(revised));
  fireEvent.timeUpdate(video, { target: { currentTime: 3 } });
  expect(note).toHaveTextContent(/^第一句。$/);
  fireEvent.timeUpdate(video, { target: { currentTime: 5 } });
  expect(note).toHaveTextContent(/^校对乙。$/);
  fireEvent.pause(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 2.5 } });
  expect(note).toHaveTextContent(/^校对甲。$/);
});

it.each(["1", "2"])("旧字幕版本 %s 回到下方中号和校对优先，只记住开关", (track) => {
  localStorage.setItem("finintel.live.subtitle.track", track);
  localStorage.setItem("finintel.live.subtitle.position", "1");
  localStorage.setItem("finintel.live.subtitle.size", "2");
  const view = render(workbench({ ...revised, raw_text: null }));
  const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
  fireEvent.timeUpdate(video, { target: { currentTime: 2 } });
  const note = () => screen.queryByRole("note", { name: "视频字幕" });
  const toggle = () => screen.getByRole("button", { name: "字幕" });
  expect(toggle()).toHaveAttribute("aria-pressed", "true");
  expect(toggle()).toHaveAttribute("title", "关闭字幕");
  expect(note()).toHaveTextContent(/^校对甲。$/);
  view.rerender(workbench(revised));
  expect(note()).toHaveTextContent(/^校对甲。$/);
  expect(note()).toHaveClass("text-sm", "@md:text-base");
  expect(note()?.parentElement).toHaveClass("bottom-24");

  fireEvent.click(toggle());
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(toggle()).toHaveAttribute("aria-pressed", "false");
  expect(toggle()).toHaveAttribute("title", "开启字幕");
  expect(note()).toBeNull();
  expect(screen.getByLabelText("录像播放器")).toBe(video);
  expect(video.currentTime).toBe(2);
  view.unmount();

  render(workbench(revised));
  const restored = screen.getByLabelText<HTMLVideoElement>("录像播放器");
  fireEvent.playing(restored);
  fireEvent.timeUpdate(restored, { target: { currentTime: 6 } });
  expect(toggle()).toHaveAttribute("aria-pressed", "false");
  expect(note()).toBeNull();
  fireEvent.click(toggle());
  expect(note()).toHaveTextContent(/^校对乙。$/);
  expect(screen.getByLabelText("录像播放器")).toBe(restored);
  expect(restored.currentTime).toBe(6);
  expect(localStorage.getItem("finintel.live.subtitle.track")).toBe("0");
});

it("根据正在播放的画面切换竖屏高度，恢复横屏不换源", () => {
  render(
    <MemoryRouter>
      <LiveWorkbench session={session} segments={[segment]} timeline={null} playback={playback} />
    </MemoryRouter>,
  );
  const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
  const frame = video.parentElement;
  expect(frame).toHaveClass("aspect-video");
  for (const [width, height] of [
    [360, 640],
    [640, 360],
  ] as const) {
    Object.defineProperties(video, {
      videoWidth: { configurable: true, value: width },
      videoHeight: { configurable: true, value: height },
    });
    fireEvent(video, new Event("resize"));
    expect(frame).toHaveClass(height > width ? "aspect-[3/4]" : "aspect-video");
    expect(screen.getByLabelText("录像播放器")).toBe(video);
  }
});
