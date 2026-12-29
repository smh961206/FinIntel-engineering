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

it.each(["LIVE", "UNKNOWN", "OFFLINE"] as const)(
  "平台 %s 时不将停滞或待确认的窗口误标在播，保留同一播放器和跟随意图",
  (platform_state) => {
    const view = render(page(initial));
    const original = video();
    fireEvent.playing(original);
    view.rerender(
      <LiveWorkbench
        session={{ ...session, platform_state, recording_input_stalled: platform_state === "LIVE" }}
        playback={initial}
        segments={[]}
        timeline={null}
      />,
    );
    expect(screen.queryByText("直播中")).toBeNull();
    expect(screen.getByText("跟随本地片段")).toBeVisible();
    expect(video()).toBe(original);
    view.rerender(page(initial));
    expect(screen.getByText("直播中")).toBeVisible();
    expect(video()).toBe(original);
  },
);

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

it("同一运行同一起点出错后，只在后续媒体发布时重连，正常增长不重复起播", () => {
  const view = render(page(initial));
  const first = video();
  fireEvent.error(first);
  fireEvent.pause(first);
  expect(screen.getByRole("alert")).toHaveTextContent("新的直播片段就绪后将自动重试");
  view.rerender(page({ ...initial }));
  expect(video()).toBe(first);
  const next = (end_ms: number) =>
    page({ ...initial, live: { run_id: "old", start_ms: 0, end_ms } });
  view.rerender(next(101152));
  const recovered = video();
  expect(recovered).not.toBe(first);
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.loadedMetadata(recovered);
  expect(play).toHaveBeenCalledOnce();
  expect(recovered.currentTime).toBeCloseTo(83.152);
  fireEvent.playing(recovered);
  view.rerender(next(107152));
  expect(video()).toBe(recovered);
  expect(play).toHaveBeenCalledOnce();
});

it.each(["暂停", "回看"])("直播源出错时保留主动%s，不因同一窗口增长而返回跟随", (mode) => {
  const view = render(page(initial));
  fireEvent.playing(video());
  if (mode === "暂停") fireEvent.pause(video());
  else fireEvent.change(rail(), { target: { value: "20000" } });
  const old = video();
  fireEvent.timeUpdate(old, { target: { currentTime: 21 } });
  fireEvent.error(old);
  view.rerender(page({ ...initial, live: { run_id: "old", start_ms: 0, end_ms: 101152 } }));
  expect(screen.getByRole("button", { name: "重试录像播放" })).toBeVisible();
  expect(rail()).toHaveValue("21000");
  expect(video()).toBe(old);
  expect(play).not.toHaveBeenCalled();
});

it("直播跨过片内长空洞后，旧窗口暂不可回看不等同于整段漏录", () => {
  const view = render(page(initial));
  fireEvent.error(video());
  const live = { run_id: "old", start_ms: 141000, end_ms: 171000 };
  view.rerender(page({ ...initial, live }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(rail()).toHaveValue("171000");
  fireEvent.change(rail(), { target: { value: "20000" } });
  expect(screen.getByText("此前片段暂不可回看")).toBeVisible();
  expect(screen.queryByLabelText("录像播放器")).toBeNull();
  expect(screen.queryByText(/跳过缺口|缺失|漏录/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "返回直播" }));
  fireEvent.loadedMetadata(video());
  expect(video().currentTime).toBe(12);
  expect(play).toHaveBeenCalledOnce();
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

it.each([false, true])("播放到右端点后转归档仍可重播，先撤回窗口 %s", (withdrawFirst) => {
  const view = render(page(initial));
  fireEvent.playing(video());
  fireEvent.timeUpdate(video(), { target: { currentTime: 95.2 } });
  const final = withdrawFirst
    ? archive
    : {
        ...archive,
        items: [
          { kind: "VIDEO" as const, segment_id: "first", start_ms: 0, end_ms: 60000 },
          { kind: "VIDEO" as const, segment_id: "last", start_ms: 60000, end_ms: 95152 },
        ],
      };
  if (withdrawFirst) {
    view.rerender(page(final, "RETRY_WAIT"));
    expect(screen.getByText(/正在等待续录片段/)).toBeVisible();
  } else view.rerender(page(initial, "STOPPED"));
  view.rerender(page(final, "STOPPED"));
  expect(screen.queryByText("此处没有已登记录像")).toBeNull();
  Object.defineProperty(video(), "duration", { value: 95.152 });
  fireEvent.loadedMetadata(video());
  expect(video().currentTime).toBeCloseTo(95.151, 3);
  fireEvent.timeUpdate(video());
  expect(rail()).toHaveValue("95152");
  expect(play).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "重新播放视频" }));
  expect(rail()).toHaveValue("0");
  Object.defineProperty(video(), "duration", { value: 95.152 });
  fireEvent.loadedMetadata(video());
  expect(play).toHaveBeenCalledOnce();
});

it("直播撤下后尾部确有断流时保留缺口，不显示已播放完成", () => {
  const view = render(page(initial));
  fireEvent.playing(video());
  fireEvent.timeUpdate(video(), { target: { currentTime: 95.2 } });
  view.rerender(page({ ...restored, live: null }, "STOPPED"));
  expect(screen.getByText("此处断流，已停止回放")).toBeVisible();
  expect(screen.queryByRole("button", { name: "重新播放视频" })).toBeNull();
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

it("归档登记期间空索引显示进度，归档到达后显示播放器", () => {
  const view = render(
    <LiveWorkbench
      session={{ ...session, recording_state: "STOPPED", recording_validation_state: "PENDING" }}
      segments={[]}
      timeline={null}
      playback={{ session_id: session.id, items: [] }}
    />,
  );
  expect(screen.getByText("正在登记已封存的录像")).toBeVisible();
  view.rerender(page(archive, "STOPPED"));
  expect(video()).toBeInTheDocument();
});

it.each(["新运行", "同一运行新片"])(
  "断线后%s首帧只显示实际解码处字幕，不使用预设跟随点",
  (kind) => {
    const next =
      kind === "新运行"
        ? restored
        : {
            ...initial,
            live: { run_id: "old", start_ms: 0, end_ms: 120834 },
          };
    const row = {
      id: "source",
      part_no: 1,
      sequence_no: 0,
      start_ms: 95834,
      end_ms: 120834,
      precision: "SEGMENT" as const,
      raw_version_id: "original",
      anchor_id: "anchor",
      corrected_version_id: "corrected",
      text: "先到原句。稍后新句。",
      word_times: [
        { offset: 0, until: 1, start_ms: 95834, end_ms: 96200 },
        { offset: 5, until: 6, start_ms: 101000, end_ms: 102000 },
      ],
    };
    const reader = (playback: Playback) => (
      <LiveWorkbench session={session} playback={playback} segments={[row]} timeline={null} />
    );
    const view = render(reader(initial));
    const old = video();
    fireEvent.playing(old);
    fireEvent.error(old);
    expect(screen.queryByRole("note", { name: "视频字幕" })).toBeNull();
    view.rerender(reader(next));
    const fresh = video();
    expect(fresh).not.toBe(old);
    fireEvent.loadedMetadata(fresh);
    expect(play).toHaveBeenCalledOnce();
    expect(screen.queryByRole("note", { name: "视频字幕" })).toBeNull();
    const origin = next.live?.start_ms ?? 0;
    Object.defineProperty(fresh, "readyState", { value: 3 });
    // 串流恢复时浏览器可以停在邻近关键帧，playing 会先于第一次 timeupdate。
    fireEvent.playing(fresh, { target: { currentTime: (98000 - origin) / 1000 } });
    expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent(/^先到原句。$/);
    expect(screen.getByText("先到原句。", { selector: "[data-source]" })).toHaveAttribute(
      "data-playing-transcript",
      "true",
    );
    expect(rail()).toHaveValue("120834");
    fireEvent.timeUpdate(fresh, { target: { currentTime: (104500 - origin) / 1000 } });
    expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent(/^稍后新句。$/);
  },
);

it.each(["douyin", "bilibili"] as const)(
  "%s 封存失败显示恢复提示，已登记的一段仍可回放",
  (platform) => {
    const failed: ApiSchemas["LiveSession"] = {
      ...session,
      platform,
      session_state: "CLOSED",
      platform_state: "OFFLINE",
      ended_at: "2026-12-20T09:10:00Z",
      recorded_ms: 0,
      recording_state: "INTERRUPTED",
      recording_validation_state: "PENDING",
      recording_stop_reason: "FAILURE",
      recording_runs: [
        {
          run_no: 1,
          started_at: session.detected_at,
          ended_at: "2026-12-20T09:08:00Z",
          archive: "PENDING",
          retired: false,
          stop_error: {
            stage: "FINALIZE",
            exception_type: "FlvContinuityError",
            ffmpeg_error_code: "EARLY_EXIT",
          },
        },
      ],
    };
    const view = render(
      <LiveWorkbench
        session={failed}
        segments={[]}
        timeline={null}
        playback={{ session_id: session.id, items: [] }}
      />,
    );
    expect(screen.getByText("录像封存失败，回放暂不可用")).toBeVisible();
    expect(screen.queryByText("暂无可播放的本地视频")).toBeNull();
    view.rerender(
      <LiveWorkbench session={failed} segments={[]} timeline={null} playback={archive} />,
    );
    expect(video()).toBeVisible();
    expect(screen.queryByText("录像封存失败，回放暂不可用")).toBeNull();
    expect(screen.getByText(/当前仅可回放已核验片段/)).toBeVisible();
  },
);

it("续录时可定位旧窗口 01:25，正式归档接替保留位置，仍可返回直播", () => {
  if (!initial.live || !restored.live) throw new Error("缺少测试窗口");
  const review: Playback = {
    ...initial,
    live: restored.live,
    history: [initial.live],
    media_gap_pending: true,
  };
  const view = render(page(review));
  fireEvent.change(rail(), { target: { value: "85000" } });
  expect(video().src).toContain("/hls/old/index.m3u8?history_start_ms=0");
  Object.defineProperty(video(), "duration", { value: 95.152 });
  fireEvent.loadedMetadata(video());
  expect(video().currentTime).toBe(85);
  fireEvent.timeUpdate(video(), { target: { currentTime: 86 } });
  view.rerender(page(restored));
  expect(video().src).toContain("/playback/first");
  Object.defineProperty(video(), "duration", { value: 95.152 });
  fireEvent.loadedMetadata(video());
  expect(video().currentTime).toBe(86);
  fireEvent.click(screen.getByRole("button", { name: "返回直播" }));
  expect(video().src).toContain("/hls/new/index.m3u8");
});
