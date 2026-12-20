import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { LiveWorkbench } from "./LiveWorkbench";

type Playback = ApiSchemas["LivePlayback"];
const session: ApiSchemas["LiveSession"] = {
  id: "session",
  creator_id: "creator",
  content_id: "content",
  platform: "douyin",
  platform_state: "LIVE",
  session_state: "ACTIVE",
  recording_state: "RECORDING",
  ai_state: "IDLE",
  started_at: null,
  ended_at: null,
  recorded_ms: 95152,
  lag_ms: null,
  revision: 1,
  detected_at: "2026-12-20T08:59:45Z",
};
const initial: Playback = {
  session_id: session.id,
  items: [],
  live: { run_id: "old", start_ms: 0, end_ms: 95152 },
};
const archive: Playback = {
  session_id: session.id,
  items: [{ kind: "VIDEO", segment_id: "first", start_ms: 0, end_ms: 95152 }],
};
const restored: Playback = {
  session_id: session.id,
  items: [
    ...archive.items,
    {
      kind: "GAP",
      segment_id: null,
      start_ms: 95152,
      end_ms: 95834,
      gap_cause: "DISCONNECT",
      gap_precision: "WALL_CLOCK_ESTIMATE",
    },
  ],
  live: { run_id: "new", start_ms: 95834, end_ms: 120834 },
};
function page(playback: Playback, recording_state = "RECORDING") {
  return (
    <LiveWorkbench
      session={{ ...session, recording_state }}
      segments={[]}
      timeline={null}
      playback={playback}
    />
  );
}
const video = () => screen.getByLabelText<HTMLVideoElement>("录像播放器");
const rail = () => screen.getByLabelText("会话回放位置");
const play = vi.fn<() => Promise<void>>().mockResolvedValue();

beforeEach(() => {
  play.mockClear();
  vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(play);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
});

afterEach(() => vi.restoreAllMocks());

it("首份媒体前等待发布，首个窗口出现时自动跟随，结束后空索引不再预告续录", () => {
  const blank = { session_id: session.id, items: [] };
  const view = render(
    <LiveWorkbench
      session={{ ...session, recording_state: "RETRY_WAIT", recorded_ms: 0 }}
      segments={[]}
      timeline={null}
      playback={blank}
    />,
  );
  expect(screen.getByText("正在等待首批可播放的直播片段")).toBeVisible();
  view.rerender(page(initial));
  expect(video().muted).toBe(true);
  fireEvent.loadedMetadata(video());
  expect(play).toHaveBeenCalledOnce();
  view.rerender(page(blank, "STOPPED"));
  expect(screen.getByText("暂无可播放的本地视频")).toBeVisible();
  expect(screen.queryByText(/直播源恢复后/)).toBeNull();
});

it.each(["RETRY_WAIT", "RECONNECT_WAIT", "RECORDING"])(
  "直播源暂退至 %s 后自动跟随新运行，保留静音选择和真实断流标记",
  (state) => {
    const view = render(page(initial));
    fireEvent.click(screen.getByLabelText("取消静音"));
    fireEvent.playing(video());
    fireEvent.timeUpdate(video(), { target: { currentTime: 89 } });
    view.rerender(page(archive, state));
    expect(screen.getByText(/正在等待续录片段/)).toBeVisible();
    expect(screen.queryByLabelText("录像播放器")).toBeNull();
    view.rerender(page(archive, "STARTING"));
    expect(screen.getByText(/正在等待续录片段/)).toBeVisible();
    view.rerender(page(restored));
    expect(video()).toHaveAttribute("src", "/api/v1/live-sessions/session/hls/new/index.m3u8");
    expect(video().muted).toBe(false);
    fireEvent.loadedMetadata(video());
    expect(video().currentTime).toBe(7);
    expect(play).toHaveBeenCalledOnce();
    expect(rail()).toHaveValue("120834");
    expect(screen.getByText("直播中")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: /断流 · .*续录间隔约 682 毫秒/ }));
    expect(screen.getByText("此处断流，已停止回放")).toBeVisible();
    expect(screen.getByText(/实际漏录时长未知/)).toBeVisible();
    view.rerender(
      page({ ...restored, live: { run_id: "third", start_ms: 95834, end_ms: 140000 } }),
    );
    expect(screen.getByText("此处断流，已停止回放")).toBeVisible();
    expect(screen.getByRole("button", { name: "返回直播" })).toBeVisible();
  },
);

it("窗口错误后索引暂空，重新发布同一运行也能恢复", () => {
  const view = render(page(initial));
  fireEvent.error(video());
  expect(screen.getByRole("button", { name: "重试直播播放" })).toBeVisible();
  view.rerender(page({ session_id: session.id, items: [] }, "RETRY_WAIT"));
  expect(screen.getByText("正在等待续录片段")).toBeVisible();
  view.rerender(page(initial));
  fireEvent.loadedMetadata(video());
  expect(play).toHaveBeenCalledOnce();
  expect(screen.getByText("直播中")).toBeVisible();
});

it("在续录等待期间主动暂停跟随，下一运行出现时保持归档暂停位置", () => {
  const view = render(page(initial));
  fireEvent.playing(video());
  fireEvent.timeUpdate(video(), { target: { currentTime: 81.125 } });
  view.rerender(page(archive, "RETRY_WAIT"));
  fireEvent.click(screen.getByRole("button", { name: "暂停跟随" }));
  const old = video();
  view.rerender(page(restored));
  expect(video()).toBe(old);
  expect(rail()).toHaveValue("81125");
  expect(screen.getByRole("button", { name: "返回直播" })).toBeVisible();
  expect(screen.getByRole("button", { name: "播放" })).toBeVisible();
});

it.each(["暂停", "回看"])("主动%s后断流换源仍保留旧会话位置", (mode) => {
  const view = render(page(initial));
  fireEvent.playing(video());
  if (mode === "暂停") fireEvent.pause(video());
  else fireEvent.change(rail(), { target: { value: "20000" } });
  fireEvent.timeUpdate(video(), { target: { currentTime: 21.5 } });
  view.rerender(page(archive, "RETRY_WAIT"));
  expect(screen.queryByText(/正在等待续录片段/)).toBeNull();
  const old = video();
  expect(old).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/first");
  view.rerender(page(restored));
  expect(video()).toBe(old);
  expect(rail()).toHaveValue("21500");
  expect(screen.getByRole("button", { name: "返回直播" })).toBeVisible();
});

it("直播窗口首次出现前已主动观看归档，不接管正在回看的视频", () => {
  const view = render(page(archive));
  const old = video();
  fireEvent.click(screen.getByRole("button", { name: "播放" }));
  fireEvent.play(old);
  fireEvent.playing(old);
  fireEvent.timeUpdate(old, { target: { currentTime: 15 } });
  view.rerender(page(restored));
  expect(video()).toBe(old);
  expect(rail()).toHaveValue("15000");
  expect(screen.getByRole("button", { name: "返回直播" })).toBeVisible();
});

it("续录没有发生而场次正常停录时，从最后一次直播位置继续播放归档", () => {
  const view = render(page(initial));
  fireEvent.playing(video());
  fireEvent.timeUpdate(video(), { target: { currentTime: 81 } });
  view.rerender(page(archive, "RETRY_WAIT"));
  view.rerender(page(archive, "STOPPED"));
  Object.defineProperty(video(), "duration", { value: 95.152 });
  fireEvent.loadedMetadata(video());
  expect(video().currentTime).toBe(81);
  expect(play).toHaveBeenCalledOnce();
  expect(screen.queryByText(/正在等待续录片段/)).toBeNull();
});

it.each(["STOPPING", "RECONNECT_WAIT"])("手动停录的 %s 不预告自动续录", (recording_state) => {
  const view = render(page(initial));
  fireEvent.playing(video());
  fireEvent.timeUpdate(video(), { target: { currentTime: 77 } });
  view.rerender(
    <LiveWorkbench
      session={{ ...session, recording_state, recording_stop_reason: "MANUAL" }}
      segments={[]}
      timeline={null}
      playback={archive}
    />,
  );
  expect(screen.queryByText(/正在等待续录片段/)).toBeNull();
  expect(video()).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/first");
  expect(rail()).toHaveValue("77000");
});

it("同一运行跨越长断点后自动跟随新窗口，正常追加片段不重复起播", () => {
  const view = render(page(initial));
  const old = video();
  fireEvent.playing(old);
  fireEvent.waiting(old);
  const live = { run_id: "old", start_ms: 499918, end_ms: 524918 };
  view.rerender(page({ ...initial, live }));
  const fresh = video();
  expect(fresh).not.toBe(old);
  fireEvent.loadedMetadata(fresh);
  expect(play).toHaveBeenCalledOnce();
  expect(fresh.currentTime).toBe(7);
  expect(rail()).toHaveValue("524918");
  view.rerender(page({ ...initial, live: { ...live, end_ms: 530918 } }));
  expect(video()).toBe(fresh);
  expect(play).toHaveBeenCalledOnce();
});
