import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { LiveWorkbench } from "./LiveWorkbench";

type Failure = (name: string, data: { fatal: boolean; response: { code: number } }) => void;
const engines = vi.hoisted(() => [] as { url?: string; options: unknown; error?: Failure }[]);

vi.mock("hls.js", () => {
  class Hls {
    static Events = { ERROR: "error" };
    static isSupported = () => true;
    constructor(options: unknown) {
      engines.push({ options });
    }
    on(name: string, callback: Failure) {
      const engine = engines.at(-1);
      if (engine && name === Hls.Events.ERROR) engine.error = callback;
    }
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
  vi.restoreAllMocks();
});

it("直播 HLS 仅因致命故障等待新片重连，旧播放器回调和权限拒绝均不能启动重试", async () => {
  const page = (end_ms: number) => (
    <LiveWorkbench
      session={{
        ...session,
        platform_state: "LIVE",
        session_state: "ACTIVE",
        recording_state: "RECORDING",
      }}
      segments={[]}
      timeline={null}
      playback={{ session_id: session.id, items: [], live: { run_id: "run", start_ms: 0, end_ms } }}
    />
  );
  const view = render(page(108000));
  await waitFor(() => expect(engines[0]?.error).toBeDefined());
  const fail = (index: number, code: number, fatal = true) => {
    act(() => engines[index]?.error?.("error", { fatal, response: { code } }));
  };
  fail(0, 503, false);
  expect(screen.queryByRole("alert")).toBeNull();
  fail(0, 503);
  expect(screen.getByRole("alert")).toHaveTextContent("直播源暂不可用");
  view.rerender(page(114000));
  await waitFor(() => expect(engines).toHaveLength(2));
  fail(0, 503);
  expect(screen.queryByRole("alert")).toBeNull();
  fail(1, 403);
  const denied = screen.getByLabelText("录像播放器");
  view.rerender(page(120000));
  expect(screen.getByRole("alert")).toHaveTextContent("当前无权播放");
  expect(screen.getByLabelText("录像播放器")).toBe(denied);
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

it("核对原始时间时，片内媒体缺口在回放提示并可跳到恢复点，保留原始可播放分片", async () => {
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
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
  fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
  fireEvent.click(screen.getByRole("button", { name: "核对原始时间" }));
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

const ends = [63000, 141000, 179999, 243000, 302999, 361374, 421373, 481373, 527253];
const interrupted: ApiSchemas["LivePlayback"] = {
  session_id: session.id,
  items: ends.map((end_ms, i) => ({
    kind: "VIDEO",
    segment_id: `part-${i}`,
    start_ms: ends[i - 1] ?? 0,
    end_ms,
  })),
  media_gaps: (
    [
      [108769, 138764],
      [255879, 285879],
      [352959, 355373],
      [488346, 518341],
    ] as const
  ).map(([start_ms, end_ms]) => ({
    kind: "GAP",
    segment_id: null,
    start_ms,
    end_ms,
    gap_cause: "DISCONNECT",
    gap_precision: "PTS",
  })),
};

it("核对原始时间时，媒体播放器一次跳过缺口仍在缺失起点停止，用户恢复后允许继续播放", async () => {
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={interrupted} />);
  await waitFor(() => expect(engines).toHaveLength(1));
  fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
  fireEvent.click(screen.getByRole("button", { name: "核对原始时间" }));
  const video = screen.getByLabelText("录像播放器");
  fireEvent.playing(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 108.5 } });
  fireEvent.timeUpdate(video, { target: { currentTime: 138.9 } });
  expect(pause).toHaveBeenCalledOnce();
  const rail = screen.getByLabelText("会话回放位置");
  expect(rail).toHaveValue("108769");
  fireEvent.timeUpdate(video, { target: { currentTime: 139 } });
  expect(screen.getByText("此处漏录")).toBeVisible();
  expect(rail).toHaveValue("108769");
  fireEvent.click(screen.getByRole("button", { name: "跳过缺口 · 00:02:18.764" }));
  expect(rail).toHaveValue("138764");
  expect(screen.queryByText("此处漏录")).toBeNull();
  await waitFor(() => expect(engines.at(-1)?.options).toEqual({ startPosition: 138.764 }));
});

it("主题和逐字稿早于片内恢复点9毫秒时，定位同一可播起点，原始缺口及时间标签保留", async () => {
  const topic = (entry_key: string, position: number, start_ms: number, end_ms: number) => ({
    entry_key,
    position,
    heading: entry_key,
    summary: "摘要",
    state: "CLOSED",
    part_no: 1,
    start_ms,
    end_ms,
    anchor_ids: [],
  });
  const timeline = {
    version_id: "v1",
    content_id: session.content_id,
    missing_ranges: [
      { start_ms: 108758, end_ms: 138753, reason: "MEDIA_DISCONTINUITY" },
      { start_ms: 255832, end_ms: 285870, reason: "MEDIA_DISCONTINUITY" },
      { start_ms: 352923, end_ms: 355369, reason: "MEDIA_DISCONTINUITY" },
      { start_ms: 488341, end_ms: 518336, reason: "MEDIA_DISCONTINUITY" },
    ],
    entries: [
      topic("开场", 0, 0, 25544),
      topic("第二段", 1, 62998, 255832),
      topic("完全缺失", 2, 260000, 285879),
      topic("恢复后的主题", 3, 285870, 527253),
    ],
  };
  const segment: ApiSchemas["TranscriptSegment"] = {
    id: "line",
    part_no: 1,
    sequence_no: 1,
    start_ms: 285870,
    end_ms: 290000,
    precision: "SEGMENT",
    raw_version_id: "raw",
    corrected_version_id: "corrected",
    anchor_id: "anchor",
    text: "恢复后的原文。",
  };
  const segments = timeline.missing_ranges.map(({ end_ms }, index) => ({
    ...segment,
    id: `line-${index}`,
    sequence_no: index,
    start_ms: end_ms,
    end_ms: end_ms + 4000,
    text: `第${index + 1}处恢复后的原文。`,
  }));
  const view = render(
    <LiveWorkbench
      session={session}
      segments={segments}
      timeline={timeline}
      playback={interrupted}
      openPanel="时间轴"
      taskStart={285870}
    />,
  );
  const rail = () => screen.getByLabelText("会话回放位置");
  expect(rail()).toHaveValue("285879");
  const nodes = view.container.querySelectorAll("[data-topic-node]");
  expect(nodes).toHaveLength(3);
  expect(nodes[2]).toHaveAttribute("data-topic-node", "恢复后的主题");
  expect(nodes[2]).toHaveStyle({ left: String((100 * 285879) / 527253) + "%" });
  expect(screen.getAllByRole("button", { name: /^断流 ·/ })).toHaveLength(4);
  expect(screen.getByRole("button", { name: /完全缺失/ })).toHaveAttribute("aria-disabled", "true");
  fireEvent.change(rail(), { target: { value: "285870" } });
  expect(screen.getByText("此处漏录")).toBeVisible();
  const row = screen.getByRole("button", { name: /恢复后的主题/ });
  expect(row).toHaveAttribute("data-source", "285870");
  fireEvent.click(row);
  expect(rail()).toHaveValue("285879");
  expect(screen.queryByText("此处漏录")).toBeNull();
  expect(row).toHaveAttribute("aria-current", "time");
  fireEvent.click(screen.getByRole("button", { name: "逐字稿" }));
  for (const [index, line] of segments.entries()) {
    const target = interrupted.media_gaps?.[index]?.end_ms;
    if (!target) throw new Error("缺少测试恢复点");
    fireEvent.change(rail(), { target: { value: "5000" } });
    const sentence = screen.getByRole("button", { name: line.text });
    fireEvent.click(sentence);
    expect(rail()).toHaveValue(String(target));
    expect(sentence).toHaveAttribute("data-playing-transcript", "true");
    expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent(line.text);
    await waitFor(() => expect(engines.at(-1)?.options).toEqual({ startPosition: target / 1000 }));
  }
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

it.each([200, 403, 503])("连续观看归档 HLS 按原始刻度确认下一帧，后片状态 %i", async (status) => {
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={interrupted} />);
  await waitFor(() => expect(engines).toHaveLength(1));
  const rail = screen.getByLabelText("会话回放位置");
  const original = screen.getByLabelText("录像播放器");
  fireEvent.playing(original);
  fireEvent.timeUpdate(original, { target: { currentTime: 108.5 } });
  fireEvent.timeUpdate(original, { target: { currentTime: 138.9 } });
  await waitFor(() => expect(engines[1]?.options).toEqual({ startPosition: 138.764 }));
  expect(rail).toHaveValue("108769");
  expect(screen.queryByText(/已略过/)).toBeNull();
  if (status === 200) {
    const active = screen.getByLabelText<HTMLVideoElement>("录像播放器");
    active.currentTime = 138.764;
    fireEvent.playing(active);
    expect(rail).toHaveValue("138764");
    expect(screen.getByRole("button", { name: "回看缺口" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "回看缺口" }));
  } else {
    act(() => engines[1]?.error?.("error", { fatal: true, response: { code: status } }));
    expect(screen.getByText(/后续录像未能播放/)).toBeVisible();
  }
  expect(screen.getByText("此处漏录")).toBeVisible();
  expect(rail).toHaveValue("108769");
  expect(screen.queryByText(/已略过/)).toBeNull();
});

it.each([
  [401, "登录已失效"],
  [403, "当前无权播放"],
  [410, "录像已过期"],
] as const)("归档 HLS 明确返回 %i 后，迟到的错误不能覆盖原因或另发 MP4", async (code, label) => {
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />);
  await waitFor(() => expect(engines[0]?.error).toBeDefined());
  const video = screen.getByLabelText("录像播放器");
  const fail = engines[0]?.error;
  act(() => fail?.("error", { fatal: true, response: { code } }));
  expect(screen.getByRole("alert")).toHaveTextContent(label);
  act(() => fail?.("error", { fatal: true, response: { code: 503 } }));
  fireEvent.error(video);
  expect(screen.getByLabelText("录像播放器")).toBe(video);
  expect(screen.getByRole("alert")).toHaveTextContent(label);
  fireEvent.click(screen.getByRole("button", { name: "重试录像播放" }));
  await waitFor(() => expect(engines[1]?.error).toBeDefined());
  act(() => fail?.("error", { fatal: true, response: { code } }));
  expect(screen.queryByRole("alert")).toBeNull();
});

it("归档清单临时失败仍可回退 MP4，旧 HLS 的权限错误不影响新播放器", async () => {
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />);
  await waitFor(() => expect(engines[0]?.error).toBeDefined());
  const fail = engines[0]?.error;
  act(() => fail?.("error", { fatal: true, response: { code: 503 } }));
  const video = screen.getByLabelText("录像播放器");
  expect(video).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/first");
  act(() => fail?.("error", { fatal: true, response: { code: 403 } }));
  expect(screen.queryByRole("alert")).toBeNull();
});

it("连续 HLS 在已缓冲片间来回定位复用引擎，未缓冲位置仍按目标起播", async () => {
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />);
  await waitFor(() => expect(engines).toHaveLength(1));
  const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
  Object.defineProperties(video, {
    readyState: { value: 4 },
    duration: { value: 120 },
    paused: { value: false },
    buffered: {
      value: { length: 2, start: (i: number) => (i ? 60 : 0), end: (i: number) => (i ? 66 : 12) },
    },
  });
  fireEvent.playing(video);
  const rail = screen.getByLabelText("会话回放位置");
  for (const ms of [61375, 7200, 65000]) {
    fireEvent.change(rail, { target: { value: String(ms) } });
    expect(screen.getByLabelText("录像播放器")).toBe(video);
    expect(video.currentTime).toBe(ms / 1000);
    fireEvent.seeked(video);
    expect(screen.getByRole("button", { name: "暂停" })).toBeVisible();
  }
  expect(engines).toHaveLength(1);
  fireEvent.change(rail, { target: { value: "45000" } });
  await waitFor(() => expect(engines[1]?.options).toEqual({ startPosition: 45 }));
  expect(screen.getByLabelText("录像播放器")).not.toBe(video);
});
