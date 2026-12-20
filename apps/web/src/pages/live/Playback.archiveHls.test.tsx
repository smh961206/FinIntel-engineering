import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { LiveWorkbench } from "./LiveWorkbench";

const engines = vi.hoisted(() => [] as { url?: string; options: unknown }[]);

vi.mock("hls.js", () => {
  class Hls {
    static Events = { ERROR: "error" };
    static isSupported = () => true;
    constructor(options: unknown) {
      engines.push({ options });
    }
    on() {}
    loadSource(url: string) {
      const engine = engines.at(-1);
      if (engine) engine.url = url;
    }
    attachMedia() {}
    destroy() {}
  }
  return { default: Hls };
});

const session: ApiSchemas["LiveSession"] = {
  id: "session",
  creator_id: "creator",
  content_id: "content",
  platform: "bilibili",
  platform_state: "OFFLINE",
  session_state: "CLOSED",
  recording_state: "STOPPED",
  ai_state: "IDLE",
  started_at: null,
  ended_at: null,
  recorded_ms: 120_000,
  lag_ms: null,
  revision: 1,
  detected_at: "2026-12-19T00:00:00Z",
};

const playback: ApiSchemas["LivePlayback"] = {
  session_id: session.id,
  items: [
    { kind: "VIDEO", segment_id: "first", start_ms: 0, end_ms: 60_000 },
    { kind: "VIDEO", segment_id: "second", start_ms: 60_000, end_ms: 120_000 },
  ],
};

beforeEach(() => {
  engines.length = 0;
  vi.stubGlobal("MediaSource", { isTypeSupported: () => true });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

it("归档连续段用一条 HLS 清单，跨过 60 秒片界仍是同一个 video", async () => {
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />);
  await waitFor(() => expect(engines).toHaveLength(1));
  expect(engines[0]?.url).toBe("/api/v1/live-sessions/session/archive-hls/first/index.m3u8");
  expect(engines[0]?.options).toEqual({ startPosition: 0 });

  const video = screen.getByLabelText("录像播放器");
  fireEvent.playing(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 60.5 } });

  expect(screen.getAllByLabelText("录像播放器")).toHaveLength(1);
  expect(screen.getByLabelText("录像播放器")).toBe(video);
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("60500");
  expect(engines).toHaveLength(1);
});

it("已核验音频连续的 56 毫秒视频片界按归档时间续播，保留真实会话时间", async () => {
  const source: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "first", start_ms: 276018, end_ms: 336018 },
      {
        kind: "GAP",
        segment_id: null,
        start_ms: 336018,
        end_ms: 336074,
        gap_cause: "UNKNOWN",
        gap_precision: "PTS",
        audio_continuous: true,
      },
      { kind: "VIDEO", segment_id: "second", start_ms: 336074, end_ms: 396074 },
    ],
  };
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={source} />);
  await waitFor(() => expect(engines).toHaveLength(1));
  const video = screen.getByLabelText("录像播放器");
  fireEvent.playing(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 60.5 } });
  const slider = screen.getByLabelText("会话回放位置");
  expect(slider).toHaveValue("336574");
  expect(screen.getByLabelText("录像播放器")).toBe(video);
  fireEvent.change(slider, { target: { value: "336050" } });
  expect(slider).toHaveValue("336074");
  await waitFor(() => expect(engines[1]?.options).toEqual({ startPosition: 60 }));
});

it("归档间仅有数值差而缺少明确 PTS 间隔时不合并 HLS 清单", () => {
  const source: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "first", start_ms: 0, end_ms: 60000 },
      { kind: "VIDEO", segment_id: "second", start_ms: 60001, end_ms: 120001 },
    ],
  };
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={source} />);
  const video = screen.getByLabelText("录像播放器");
  expect(video).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/first");
  fireEvent.playing(video);
  expect(document.querySelector("video[hidden]")).toBeNull();
  fireEvent.ended(video);
  expect(screen.getByText("此处没有已登记录像")).toBeVisible();
});

it("片内媒体缺口在回放提示并可跳到恢复点，保留原始可播放分片", async () => {
  const withGap: ApiSchemas["LivePlayback"] = {
    ...playback,
    media_gaps: [
      {
        kind: "GAP",
        segment_id: null,
        start_ms: 20_000,
        end_ms: 40_000,
        gap_cause: "DISCONNECT",
        gap_precision: "PTS",
      },
    ],
  };
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={withGap} />);
  await waitFor(() => expect(engines).toHaveLength(1));
  const video = screen.getByLabelText("录像播放器");
  fireEvent.playing(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 25 } });
  expect(screen.getByText("此处漏录")).toBeVisible();
  expect(screen.getByLabelText("录像播放器")).toBe(video);
  expect(screen.queryByText(/媒体缺口.*处/)).toBeNull();
  const slider = screen.getByRole("slider", { name: "会话回放位置" });
  Object.defineProperty(slider, "setPointerCapture", { configurable: true, value: vi.fn() });
  fireEvent.pointerDown(slider, { pointerId: 1 });
  fireEvent.change(slider, { target: { value: "30000" } });
  fireEvent.pointerUp(slider, { pointerId: 1 });
  expect(slider).toHaveValue("30000");
  expect(screen.getByText("此处漏录")).toBeVisible();
  expect(screen.getByText("缺失 20 秒")).toBeVisible();
  expect(screen.queryByLabelText("录像播放器")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "跳过缺口 · 00:00:40" }));
  expect(slider).toHaveValue("40000");
  await waitFor(() => expect(engines.at(-1)?.options).toEqual({ startPosition: 40 }));
  expect(screen.queryByText("此处漏录")).toBeNull();
  expect(screen.getByLabelText("录像播放器")).toBeVisible();
});

it("真实断流不并入连续清单，恢复点的新连续段另起清单", async () => {
  const withGap: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "first", start_ms: 0, end_ms: 60_000 },
      {
        kind: "GAP",
        segment_id: null,
        start_ms: 60_000,
        end_ms: 65_000,
        gap_cause: "DISCONNECT",
        gap_precision: "PTS",
      },
      { kind: "VIDEO", segment_id: "second", start_ms: 65_000, end_ms: 125_000 },
      { kind: "VIDEO", segment_id: "third", start_ms: 125_000, end_ms: 185_000 },
    ],
  };
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={withGap} />);
  fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
    target: { value: "60000" },
  });
  expect(screen.getByText("此处断流，已停止回放")).toBeVisible();
  expect(screen.queryByLabelText("录像播放器")).toBeNull();
  fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
    target: { value: "65000" },
  });
  await waitFor(() => expect(engines).toHaveLength(1));
  expect(engines[0]?.url).toBe("/api/v1/live-sessions/session/archive-hls/second/index.m3u8");
});
