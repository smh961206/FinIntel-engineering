import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

    fireEvent.pointerMove(video, { pointerType: "mouse" });
    expect(wrapper).toHaveClass("bottom-24");
    expect(controls).not.toHaveClass("opacity-0");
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

it("旧响应缺原稿时不冒用校对稿，补齐原稿后独立恢复选项并保留播放器", async () => {
  const keys = ["track", "position", "size"].map((k) => "finintel.live.subtitle." + k);
  try {
    const view = render(workbench({ ...revised, raw_text: null }));
    const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
    fireEvent.timeUpdate(video, { target: { currentTime: 2 } });
    const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
    click("字幕设置");
    const dialog = await screen.findByRole("dialog", { name: "字幕设置" });
    const choose = (name: string) => fireEvent.click(within(dialog).getByRole("button", { name }));
    choose("原稿");
    expect(dialog).toHaveTextContent("此处没有可用的原稿，暂不显示字幕");
    expect(screen.queryByRole("note", { name: "视频字幕" })).toBeNull();
    choose("双行对照");
    expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent(/^校对甲。$/);
    choose("上方");
    choose("大");
    fireEvent.keyDown(document, { key: "Escape" });
    view.rerender(workbench(revised));
    const note = screen.getByRole("note", { name: "视频字幕" });
    expect(note).toHaveTextContent(/^第一句。校对甲。$/);
    expect(screen.getByLabelText("录像播放器")).toBe(video);
    expect(video.currentTime).toBe(2);
    view.unmount();
    render(workbench(revised));
    click("字幕设置");
    const settings = await screen.findByRole("dialog", { name: "字幕设置" });
    for (const name of ["双行对照", "大", "上方"])
      expect(within(settings).getByRole("button", { name })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    for (const key of keys) expect(localStorage.getItem(key)).toMatch(/^\d$/);
  } finally {
    keys.forEach((key) => localStorage.removeItem(key));
  }
});
