import { act, within, fireEvent, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LiveWorkbench } from "./LiveWorkbench";
import { playbackView } from "./playbackTime";
import { render, session, first, timeline, livePlayback } from "../../test/liveWorkbench";
import userEvent from "@testing-library/user-event";
import type { ApiSchemas } from "../../api/client";

function expectCompactPlayer() {
  const media = within(screen.getByRole("region", { name: "媒体回放" }));
  expect(media.queryByRole("heading")).toBeNull();
  expect(media.queryByText(/个片段|有效录像|录像缺失|时间轴总长|时间轴至/)).toBeNull();
  expect(media.queryByRole("button", { name: /^(前进|后退) 10 秒$/ })).toBeNull();
  expect(media.queryByRole("button", { name: /处录像缺口/ })).toBeNull();
  expect(media.getByRole("slider", { name: "会话回放位置" })).toBeVisible();
}

it("连续定位在目标实际播放前保持缓冲与播放意图，暂停定位在画面就绪后才恢复播放入口", async () => {
  const user = userEvent.setup();
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 10000 },
      { kind: "VIDEO", segment_id: "b", start_ms: 10000, end_ms: 30000 },
    ],
  };
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />);
  const media = within(screen.getByRole("region", { name: "媒体回放" }));
  const video = () => media.getByLabelText("录像播放器");
  const rail = media.getByRole("slider", { name: "会话回放位置" });
  const seek = (value: string) => fireEvent.change(rail, { target: { value } });
  fireEvent.playing(video());
  seek("12000");
  expect(media.getByText("正在缓冲")).toBeVisible();
  expect(media.queryByRole("button", { name: "播放视频" })).toBeNull();
  expect(media.getByRole("button", { name: "暂停" })).toBeVisible();
  fireEvent.canPlay(video());
  fireEvent.seeked(video());
  expect(media.getByText("正在缓冲")).toBeVisible();
  rail.focus();
  await user.keyboard("{ArrowRight}");
  expect(rail).toHaveValue("17000");
  expect(media.getByRole("button", { name: "暂停" })).toBeVisible();
  expect(media.getByText("正在缓冲")).toBeVisible();
  fireEvent.playing(video());
  expect(media.queryByText("正在缓冲")).toBeNull();
  expect(media.getByRole("button", { name: "暂停" })).toBeVisible();

  fireEvent.pause(video());
  seek("22000");
  expect(media.getByText("正在缓冲")).toBeVisible();
  const center = media.getByRole("button", { name: "播放视频" });
  expect(center.querySelector(".lucide-play")).toBeNull();
  Object.defineProperty(video(), "seeking", { value: true, configurable: true });
  fireEvent.canPlay(video());
  expect(media.getByText("正在缓冲")).toBeVisible();
  Object.defineProperty(video(), "seeking", { value: false, configurable: true });
  fireEvent.seeked(video());
  expect(media.queryByText("正在缓冲")).toBeNull();
  expect(center.querySelector(".lucide-play")).toBeInTheDocument();
});

it("录像 Range 临时失败会在原位置自动重试一次，持续失败保留手动重试", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 30000 }],
  };
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />);
  const media = within(screen.getByRole("region", { name: "媒体回放" }));
  const video = () => media.getByLabelText("录像播放器");
  const rail = media.getByRole("slider", { name: "会话回放位置" });
  const fail = () => {
    Object.defineProperty(video(), "error", { value: { code: 4 }, configurable: true });
    fireEvent.error(video());
  };
  fireEvent.playing(video());
  fireEvent.change(rail, { target: { value: "17000" } });
  const original = video();
  fail();
  expect(video()).not.toBe(original);
  expect(rail).toHaveValue("17000");
  expect(media.getByText("正在缓冲")).toBeVisible();
  expect(media.getByRole("button", { name: "暂停" })).toBeVisible();
  expect(media.queryByRole("button", { name: "重试录像播放" })).toBeNull();
  fail();
  expect(media.getByRole("button", { name: "重试录像播放" })).toBeVisible();
});

it("按会话偏移跨片，断流不加载后片，显式恢复并可从文字重新定位", async () => {
  const user = userEvent.setup();
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 2000 },
      { kind: "VIDEO", segment_id: "b", start_ms: 2000, end_ms: 4000 },
      { kind: "GAP", gap_cause: "DISCONNECT", segment_id: null, start_ms: 4000, end_ms: 7000 },
      { kind: "VIDEO", segment_id: "c", start_ms: 7000, end_ms: 9000 },
    ],
  };
  render(
    <LiveWorkbench
      session={session}
      segments={[{ ...first, start_ms: 2500, end_ms: 3000 }]}
      timeline={timeline}
      playback={playback}
    />,
  );
  expectCompactPlayer();
  expect(screen.getByText("/ 00:00:09")).toBeVisible();
  const video = () => screen.getByLabelText("录像播放器");
  expect(video()).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/a");
  fireEvent.playing(video());
  const warm = document.querySelector("video[hidden]");
  expect(warm).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/b");
  fireEvent.ended(video());
  expect(video()).toBe(warm);
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("2000");
  fireEvent.playing(video());
  expect(document.querySelector("video[hidden]")).toBeNull();

  expect(video()).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/b");
  fireEvent.ended(video());
  expect(screen.queryByLabelText("录像播放器")).toBeNull();
  await user.click(screen.getByRole("button", { name: "跳过缺口 · 00:00:07" }));
  expect(video()).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/c");
  await user.click(screen.getByRole("button", { name: "定位录像 00:00:02" }));
  Object.defineProperty(video(), "duration", { value: 2 });
  fireEvent.loadedMetadata(video());
  expect(video()).toHaveProperty("currentTime", 0.5);
  fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
    target: { value: "4000" },
  });
  expect(screen.getByText("此处断流，已停止回放")).toBeVisible();
  fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
    target: { value: "7000" },
  });
  expect(video()).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/c");
});

function splitPlayback(
  ms: number,
  overrides: Partial<ApiSchemas["PlaybackSpan"]> = {},
): ApiSchemas["LivePlayback"] {
  return {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 62999 },
      {
        kind: "GAP",
        segment_id: null,
        gap_cause: "UNKNOWN",
        gap_precision: "PTS",
        start_ms: 62999,
        end_ms: 62999 + ms,
        ...overrides,
      },
      { kind: "VIDEO", segment_id: "b", start_ms: 62999 + ms, end_ms: 122999 },
    ],
  };
}

it.each([1, 2, 3, 4, 5, 6, 33, 34, 35, 56, 100])(
  "相邻归档间 %i 毫秒 PTS 间隔预载续播，拖入间隔落到后片真实起点",
  (ms) => {
    const proof = ms > 34 ? { audio_continuous: true } : {};
    const playback = splitPlayback(ms, proof);
    render(
      <LiveWorkbench session={session} segments={[]} timeline={undefined} playback={playback} />,
    );
    const video = () => screen.getByLabelText("录像播放器");
    const rail = screen.getByLabelText("会话回放位置");
    expect(rail).toHaveAttribute("max", "122999");
    expect(screen.queryByRole("button", { name: /处录像缺口|录像缺口 ·/ })).toBeNull();
    fireEvent.playing(video());
    const warm = document.querySelector("video[hidden]");
    expect(warm).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/b");
    fireEvent.ended(video());
    expect(video()).toBe(warm);
    expect(rail).toHaveValue(String(62999 + ms));
    fireEvent.change(rail, { target: { value: String(62999 + ms - 1) } });
    expect(rail).toHaveValue(String(62999 + ms));
    expect(video()).toHaveAttribute("src", "/api/v1/live-sessions/session/playback/b");
    expect(playback).toEqual(splitPlayback(ms, proof));
  },
);

it("音频连续证据仅适用于有界的 PTS 视频片界，不允许跨断流、估算或不可用录像", () => {
  for (const source of [
    splitPlayback(56),
    splitPlayback(56, { audio_continuous: false }),
    splitPlayback(101, { audio_continuous: true }),
    splitPlayback(56, { audio_continuous: true, gap_cause: "DISCONNECT" }),
    splitPlayback(56, { audio_continuous: true, gap_cause: "MANUAL_STOP" }),
    splitPlayback(56, { audio_continuous: true, gap_precision: "WALL_CLOCK_ESTIMATE" }),
    splitPlayback(56, { audio_continuous: true, kind: "UNAVAILABLE" }),
  ]) {
    const view = playbackView(source);
    expect(view.items).toEqual(source.items);
    expect(view.resolve(63000)).toBe(63000);
  }
});

it.each([
  [35, "UNKNOWN", "PTS", "录像缺口"],
  [34, "DISCONNECT", "PTS", "断流"],
  [33, "CAPTURE_PAUSE", "PTS", "录制暂停"],
  [34, "MANUAL_STOP", "PTS", "手动停录"],
  [1, "DISCONNECT", "PTS", "断流"],
  [1, "CAPTURE_PAUSE", "PTS", "录制暂停"],
  [1, "MANUAL_STOP", "PTS", "手动停录"],
  [1, "UNKNOWN", "WALL_CLOCK_ESTIMATE", "录像缺口"],
  [1, "UNKNOWN", null, "录像缺口"],
  [1, null, "PTS", "录像缺口"],
] as const)("保留 %i 毫秒 %s %s 提示，停止且不预载", (ms, gap_cause, gap_precision, label) => {
  const playback = splitPlayback(ms, { gap_cause, gap_precision });
  render(
    <LiveWorkbench session={session} segments={[]} timeline={undefined} playback={playback} />,
  );
  if (gap_cause === "DISCONNECT") {
    expect(gap_precision).toBe("PTS");
    fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
    fireEvent.click(screen.getByRole("button", { name: "核对原始时间" }));
  }
  const video = screen.getByLabelText("录像播放器");
  fireEvent.playing(video);
  expect(document.querySelector("video[hidden]")).toBeNull();
  fireEvent.ended(video);
  expect(screen.getByText("此处" + label + "，已停止回放")).toBeVisible();
  expect(screen.queryByRole("button", { name: "1 处录像缺口" })).toBeNull();
  expect(screen.getByRole("button", { name: new RegExp(`^${label} ·`) })).toBeVisible();
});

it("毫秒间隔只有在两侧都有紧邻的可播放归档时才衔接", () => {
  const source = splitPlayback(1);
  const [a, gap, b] = source.items;
  if (!a || !gap || !b) throw new Error("缺少测试片段");
  for (const items of [
    [gap, b],
    [a, gap],
    [a, gap, { ...b, start_ms: 63001 }],
    [{ ...a, end_ms: 62998 }, gap, b],
    [a, gap, { ...b, kind: "UNAVAILABLE" as const, segment_id: null }],
    [a, gap, { ...b, segment_id: null }],
    [a, { ...gap, end_ms: null }],
    [a, b],
  ]) {
    const view = playbackView({ ...source, items });
    expect(view.items).toEqual(items);
    expect(view.resolve(62999)).toBe(62999);
  }
});

it("首录前等待不进入回放，录像开始后的真实暂停仍保留", () => {
  const source: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    playback_origin_ms: 31382,
    items: [
      {
        kind: "GAP",
        segment_id: null,
        start_ms: 0,
        end_ms: 31382,
        gap_cause: "CAPTURE_PAUSE",
        gap_precision: "WALL_CLOCK_ESTIMATE",
      },
      { kind: "VIDEO", segment_id: "a", start_ms: 31382, end_ms: 100000 },
      {
        kind: "GAP",
        segment_id: null,
        start_ms: 100000,
        end_ms: 105000,
        gap_cause: "CAPTURE_PAUSE",
        gap_precision: "WALL_CLOCK_ESTIMATE",
      },
      { kind: "VIDEO", segment_id: "b", start_ms: 105000, end_ms: 473639 },
    ],
  };
  const view = playbackView(source);
  expect(view.origin_ms).toBe(31382);
  expect(view.items).toEqual(source.items.slice(1));
  expect(view.items.filter((item) => item.kind === "GAP")).toHaveLength(1);

  // 没有紧邻的首段媒体时不能猜测为等待，也不能把真实断流删掉。
  const leading = source.items[0];
  const video = source.items[1];
  if (!leading || !video) throw new Error("缺少测试片段");
  for (const first of [
    { ...leading, gap_cause: "DISCONNECT" as const },
    { ...leading, end_ms: null },
    leading,
  ]) {
    const items =
      first.end_ms === 31382 && first.gap_cause === "CAPTURE_PAUSE" ? [first] : [first, video];
    const unchanged = playbackView({ ...source, items });
    expect(unchanged.origin_ms).toBe(0);
    expect(unchanged.items).toEqual(items);
  }
});

it("历史场次从首份真实媒体开始计时，不把首录前等待标成录制暂停", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    playback_origin_ms: 31382,
    items: [
      {
        kind: "GAP",
        segment_id: null,
        start_ms: 0,
        end_ms: 31382,
        gap_cause: "CAPTURE_PAUSE",
        gap_precision: "WALL_CLOCK_ESTIMATE",
      },
      { kind: "VIDEO", segment_id: "a", start_ms: 31382, end_ms: 473639 },
    ],
  };
  render(
    <LiveWorkbench session={session} segments={[]} timeline={undefined} playback={playback} />,
  );
  const rail = screen.getByLabelText("会话回放位置");
  expect(rail).toHaveAttribute("min", "31382");
  expect(rail).toHaveAttribute("max", "473639");
  expect(rail).toHaveValue("31382");
  expect(screen.queryByText(/录制暂停/)).toBeNull();
  expect(screen.getByLabelText("媒体回放")).toHaveTextContent("00:00:00 / 00:07:22");
});

it("断流保留毫秒边界，越过可解码尾部不误放片头", async () => {
  const user = userEvent.setup();
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 60136 },
      { kind: "GAP", gap_cause: "DISCONNECT", segment_id: null, start_ms: 60136, end_ms: 60456 },
      { kind: "VIDEO", segment_id: "b", start_ms: 60456, end_ms: 70000 },
    ],
  };
  render(
    <LiveWorkbench session={session} segments={[]} timeline={undefined} playback={playback} />,
  );
  fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
    target: { value: "60135" },
  });
  const video = screen.getByLabelText("录像播放器");
  Object.defineProperty(video, "duration", { value: 59.999 });
  fireEvent.loadedMetadata(video);
  expect(screen.queryByLabelText("录像播放器")).toBeNull();
  await user.click(screen.getByText("返回本片开头"));
  expect(screen.getByLabelText("录像播放器")).toHaveAttribute(
    "src",
    "/api/v1/live-sessions/session/playback/a",
  );
  fireEvent.click(
    screen.getByRole("button", { name: "断流 · 00:01:00.136 – 00:01:00.456 · 320 毫秒" }),
  );
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("60136");
  expect(screen.getByRole("button", { name: "跳过缺口 · 00:01:00.456" })).toHaveTextContent(
    /^跳过缺口$/,
  );
});

it("录像不可用沿用漏录的黄色圆角跳过样式", async () => {
  const user = userEvent.setup();
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 4000 },
      { kind: "UNAVAILABLE", segment_id: null, start_ms: 4000, end_ms: 6000 },
      { kind: "VIDEO", segment_id: "c", start_ms: 6000, end_ms: 9000 },
    ],
  };
  render(
    <LiveWorkbench session={session} segments={[]} timeline={undefined} playback={playback} />,
  );
  fireEvent.click(screen.getByRole("button", { name: /录像不可用 · 00:00:04 – 00:00:06/ }));
  expect(screen.getByText("此段录像不可用")).toBeVisible();
  expect(screen.getByText("缺失 2 秒")).toBeVisible();
  const skip = screen.getByRole("button", { name: "跳过缺口 · 00:00:06" });
  expect(skip).toHaveTextContent(/^跳过缺口$/);
  expect(skip).toHaveClass("rounded-full", "bg-amber-300", "text-zinc-950");
  expect(skip.querySelector("svg")).not.toBeNull();
  await user.click(skip);
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("6000");
});

it("开放断流在刷新后只允许从紧邻的可用恢复点续播", async () => {
  const user = userEvent.setup();
  const view = (state: "open" | "missing" | "ready") => {
    const items: ApiSchemas["PlaybackSpan"][] = [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 8000 },
      {
        kind: "GAP",
        gap_cause: "DISCONNECT",
        segment_id: null,
        start_ms: 8000,
        end_ms: state === "open" ? null : 12000,
      },
    ];
    if (state !== "open")
      items.push(
        {
          kind: state === "missing" ? "UNAVAILABLE" : "VIDEO",
          segment_id: state === "missing" ? null : "b",
          start_ms: 12000,
          end_ms: 18000,
        },
        { kind: "VIDEO", segment_id: "c", start_ms: 18000, end_ms: 20000 },
      );
    return (
      <LiveWorkbench
        session={session}
        segments={[]}
        timeline={undefined}
        playback={{ session_id: session.id, items }}
      />
    );
  };
  const { rerender } = render(view("open"));
  fireEvent.click(screen.getByRole("button", { name: /断流 ·/ }));
  expect(screen.queryByText(/跳过缺口/)).toBeNull();
  expect(screen.getByText(/00:00:08 – 尚未恢复/)).toBeVisible();
  rerender(view("missing"));
  expect(
    screen.getByRole("button", { name: "录像不可用 · 00:00:12 – 00:00:18 · 6 秒" }),
  ).toBeInTheDocument();
  expect(screen.getByText(/缺失 4 秒/)).toBeVisible();
  expect(screen.queryByText(/跳过缺口/)).toBeNull();
  expect(screen.getByText(/恢复点暂无可播放录像/)).toBeVisible();
  rerender(view("ready"));
  expect(screen.queryByLabelText("录像播放器")).toBeNull();
  expect(screen.getByText("缺失 4 秒")).toBeVisible();
  expect(screen.getByRole("button", { name: "跳过缺口 · 00:00:12" })).toBeVisible();
  expect(screen.queryByText("回看断流前")).toBeNull();
  await user.click(screen.getByText("跳过缺口"));
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("12000");
  expect(screen.getByLabelText("录像播放器")).toHaveAttribute(
    "src",
    "/api/v1/live-sessions/session/playback/b",
  );
});

it("播放器精简控制栏，通过进度条查看缺口并定位到准确的会话偏移", async () => {
  const user = userEvent.setup();
  render(
    <LiveWorkbench
      session={session}
      segments={[]}
      timeline={null}
      playback={{
        session_id: session.id,
        items: [
          { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 1000000 },
          {
            kind: "GAP",
            segment_id: null,
            start_ms: 1000000,
            end_ms: 1387107,
            gap_precision: "PTS",
          },
          { kind: "VIDEO", segment_id: "b", start_ms: 1387107, end_ms: 4712875 },
          {
            kind: "GAP",
            segment_id: null,
            start_ms: 4712875,
            end_ms: 4826768,
            gap_precision: "WALL_CLOCK_ESTIMATE",
          },
          { kind: "VIDEO", segment_id: "c", start_ms: 4826768, end_ms: 5010000 },
        ],
      }}
    />,
  );
  expectCompactPlayer();
  expect(screen.getByText("/ 01:23:30")).toBeVisible();
  const rail = screen.getByRole("slider", { name: "会话回放位置" });
  expect(rail).toHaveAttribute("max", "5010000");
  const video = screen.getByLabelText("录像播放器");
  expect(screen.queryByRole("button", { name: "2 处录像缺口" })).toBeNull();
  expect(screen.queryByRole("button", { name: "后退 10 秒" })).toBeNull();
  expect(screen.queryByRole("button", { name: "前进 10 秒" })).toBeNull();
  const markers = screen.getAllByRole("button", { name: /^录像缺口 ·/ });
  expect(markers).toHaveLength(2);
  const marker = screen.getByRole("button", { name: /^录像缺口 · 01:18:32.875/ });
  marker.focus();
  expect(await screen.findByRole("tooltip")).toHaveTextContent("01:18:32.875");
  expect(screen.getByLabelText("录像播放器")).toBe(video);
  await user.keyboard("{Enter}");
  expect(rail).toHaveValue("4712875");
  expect(marker).toHaveFocus();
  expect(screen.queryByLabelText("录像播放器")).toBeNull();
  expect(screen.getByText("此处录像缺口，已停止回放")).toBeVisible();
  expect(screen.queryByRole("list", { name: "录像缺口明细" })).toBeNull();
  expect(rail).toHaveValue("4712875");
});

it("断流墙钟估算只说明续录间隔，保留跳过缺口操作", () => {
  const playback = splitPlayback(1550, {
    gap_cause: "DISCONNECT",
    gap_precision: "WALL_CLOCK_ESTIMATE",
  });
  render(
    <LiveWorkbench session={session} segments={[]} timeline={undefined} playback={playback} />,
  );
  fireEvent.click(screen.getByRole("button", { name: /断流 · .*续录间隔约 2 秒/ }));
  expect(screen.getByText("续录间隔约 2 秒，实际漏录时长未知")).toBeVisible();
  expect(screen.getByRole("button", { name: /跳过缺口/ })).toBeVisible();
});

it("估算的停录空档不计作断流，旧数据未标原因时仅显示缺口", async () => {
  const user = userEvent.setup();
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      {
        kind: "GAP",
        segment_id: null,
        start_ms: 0,
        end_ms: 6000,
        gap_cause: "CAPTURE_PAUSE",
        gap_precision: "WALL_CLOCK_ESTIMATE",
      },
      { kind: "VIDEO", segment_id: "a", start_ms: 6000, end_ms: 11000 },
      { kind: "GAP", segment_id: null, start_ms: 11000, end_ms: null },
    ],
  };
  render(
    <LiveWorkbench session={session} segments={[]} timeline={undefined} playback={playback} />,
  );
  const marker = screen.getByRole("button", { name: /录像缺口 · 00:00:11/ });
  marker.focus();
  expect(await screen.findByRole("tooltip")).toHaveTextContent(/录像缺口 · 00:00:11/);
  await user.keyboard("{Shift>}{Tab}{/Shift}");
  expect(screen.getByRole("tooltip")).toHaveTextContent(/录制暂停 · .*约 6 秒/);
  await user.keyboard("{Enter}");
  expect(screen.getByText("按本机时钟估算，缺失约 6 秒")).toBeVisible();
  expect(screen.queryByText(/断流/)).toBeNull();
});

it("切换面板保留同一播放器，键盘按秒定位，缺口停止后仍能回查", async () => {
  const user = userEvent.setup();
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 5000 },
      { kind: "GAP", segment_id: null, start_ms: 5000, end_ms: 7000, gap_cause: "DISCONNECT" },
      { kind: "VIDEO", segment_id: "b", start_ms: 7000, end_ms: 9000 },
    ],
  };
  render(
    <LiveWorkbench session={session} segments={[first]} timeline={timeline} playback={playback} />,
  );
  expect(screen.queryByRole("button", { name: /媒体回放/ })).toBeNull();
  expect(screen.queryByRole("button", { name: "重新加载直播流" })).toBeNull();
  expect(screen.getByLabelText("录像播放器")).not.toHaveAttribute("controls");
  const video = screen.getByLabelText("录像播放器");
  for (const name of ["时间轴", "逐字稿"]) {
    await user.click(screen.getByRole("button", { name }));
    expect(screen.getByLabelText("录像播放器")).toBe(video);
  }
  const slider = screen.getByRole("slider", { name: "会话回放位置" });
  slider.focus();
  await user.keyboard("{ArrowRight}");
  expect(slider).toHaveValue("5000");
  expect(screen.queryByLabelText("录像播放器")).toBeNull();
  expect(screen.getByText("此处断流，已停止回放")).toBeVisible();
  await user.keyboard("{Shift>}{ArrowLeft}{/Shift}");
  expect(slider).toHaveValue("0");
  expect(screen.getByLabelText("录像播放器")).toHaveAttribute(
    "src",
    "/api/v1/live-sessions/session/playback/a",
  );
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("0");
});

it("刷新只重建本地直播流，加载中防重复，失败可重试，回放刷新返回直播", () => {
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  try {
    render(
      <LiveWorkbench
        session={session}
        segments={[first]}
        timeline={timeline}
        playback={{
          session_id: session.id,
          items: [],
          live: { run_id: "run", start_ms: 0, end_ms: 80000 },
        }}
      />,
    );
    const video = () => screen.getByLabelText("录像播放器");
    const refresh = screen.getByRole("button", { name: "重新加载直播流" });
    expect(screen.queryByRole("button", { name: /处录像缺口/ })).toBeNull();
    const original = video();
    const search = screen.getByLabelText("搜索整场逐字稿");
    fireEvent.change(search, { target: { value: "目标" } });
    fireEvent.click(refresh);
    expect(video()).not.toBe(original);
    expect(video()).toHaveAttribute("src", "/api/v1/live-sessions/session/hls/run/index.m3u8");
    expect(refresh).toBeDisabled();
    expect(search).toHaveValue("目标");
    fireEvent.error(video());
    expect(refresh).toBeEnabled();
    const failed = video();
    fireEvent.click(screen.getByRole("button", { name: "重试直播播放" }));
    expect(video()).not.toBe(failed);
    fireEvent.canPlay(video());
    expect(refresh).toBeEnabled();
    expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("80000");
    fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
      target: { value: "20000" },
    });
    const replay = video();
    expect(refresh).toHaveAttribute("title", "刷新并返回直播");
    const returnLive = screen.getByRole("button", { name: "返回直播" });
    const volumeControl = screen.getByRole("button", { name: /^(静音|取消静音)$/ });
    expect(
      returnLive.compareDocumentPosition(volumeControl) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    fireEvent.click(refresh);
    expect(video()).not.toBe(replay);
    expect(screen.getByText("跟随本地片段")).toBeVisible();
    expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("80000");
    expect(screen.queryByRole("button", { name: "返回直播" })).toBeNull();
  } finally {
    support.mockRestore();
  }
});

it("默认跟随直播，拖动回看时保留两类缺口，录像断流处停住并可返回直播", () => {
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  try {
    render(
      <LiveWorkbench
        session={session}
        segments={[]}
        timeline={timeline}
        playback={{
          session_id: session.id,
          items: [
            { kind: "GAP", segment_id: null, start_ms: 0, end_ms: 8000, gap_cause: "DISCONNECT" },
          ],
          live: { run_id: "run", start_ms: 8000, end_ms: 80000 },
        }}
      />,
    );
    const rail = screen.getByRole("slider", { name: "会话回放位置" });
    expect(rail).toHaveValue("80000");
    expectCompactPlayer();
    expect(rail).toHaveAttribute("max", "80000");
    expect(screen.getByText("跟随本地片段")).toBeVisible();
    expect(screen.getByLabelText("录像播放器")).toHaveAttribute(
      "src",
      "/api/v1/live-sessions/session/hls/run/index.m3u8",
    );
    expect(
      within(screen.getByRole("region", { name: "主题时间轴" })).getByText("转写缺失"),
    ).toBeVisible();
    fireEvent.change(rail, { target: { value: "42000" } });
    expect(screen.getByRole("button", { name: "返回直播" })).toBeVisible();
    fireEvent.change(rail, { target: { value: "80000" } });
    expect(screen.getByText("跟随本地片段")).toBeVisible();
    fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
      target: { value: "5000" },
    });
    expect(screen.getByText("此处断流，已停止回放")).toBeVisible();
    expect(screen.queryByLabelText("录像播放器")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "返回直播" }));
    expect(screen.getByLabelText("录像播放器")).toBeVisible();
  } finally {
    support.mockRestore();
  }
});

it("直播进度条拖到最右端时立即进入直播，窗口继续增长也保持跟随", () => {
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  try {
    const page = (end_ms: number) => (
      <LiveWorkbench
        session={session}
        segments={[]}
        timeline={timeline}
        playback={livePlayback("run", end_ms)}
      />
    );
    const view = render(page(80_000));
    const rail = () => screen.getByRole("slider", { name: "会话回放位置" });
    fireEvent.change(rail(), { target: { value: "42000" } });
    expect(screen.getByRole("button", { name: "返回直播" })).toBeVisible();

    const input = rail();
    Object.defineProperty(input, "setPointerCapture", { configurable: true, value: vi.fn() });
    fireEvent.pointerDown(input, { pointerId: 1 });
    fireEvent.change(input, { target: { value: "80000" } });
    expect(screen.getByText("跟随本地片段")).toBeVisible();
    expect(screen.queryByRole("button", { name: "返回直播" })).toBeNull();

    view.rerender(page(85_000));
    fireEvent.pointerUp(input, { pointerId: 1 });

    expect(screen.getByText("跟随本地片段")).toBeVisible();
    expect(screen.queryByRole("button", { name: "返回直播" })).toBeNull();
    expect(rail()).toHaveValue("85000");
  } finally {
    support.mockRestore();
  }
});

it("小窗进度条拖到最右端时立即进入直播并同步 Media Session 位置", async () => {
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  type SeekHandler = (details: { action: "seekto"; seekTime?: number; fastSeek?: boolean }) => void;
  const handlers = new Map<string, SeekHandler | null>();
  const mediaSession = {
    setActionHandler: vi.fn((action: string, handler: SeekHandler | null) => {
      handlers.set(action, handler);
    }),
    setPositionState: vi.fn(),
  };
  const mediaDescriptor = Object.getOwnPropertyDescriptor(navigator, "mediaSession");
  const pipDescriptor = Object.getOwnPropertyDescriptor(document, "pictureInPictureElement");
  try {
    Object.defineProperty(navigator, "mediaSession", { configurable: true, value: mediaSession });
    Object.defineProperty(document, "pictureInPictureElement", {
      configurable: true,
      value: null,
      writable: true,
    });
    render(
      <LiveWorkbench
        session={session}
        segments={[]}
        timeline={timeline}
        playback={livePlayback("run")}
      />,
    );
    const rail = () => screen.getByRole("slider", { name: "会话回放位置" });
    fireEvent.change(rail(), { target: { value: "42000" } });
    expect(screen.getByRole("button", { name: "返回直播" })).toBeVisible();

    const video = screen.getByLabelText("录像播放器");
    Object.defineProperty(document, "pictureInPictureElement", {
      configurable: true,
      value: video,
      writable: true,
    });
    fireEvent(video, new Event("enterpictureinpicture"));
    await waitFor(() =>
      expect(mediaSession.setPositionState).toHaveBeenLastCalledWith(
        expect.objectContaining({ duration: 80, position: 42, playbackRate: 1 }),
      ),
    );
    const seek = handlers.get("seekto");
    expect(seek).toBeTypeOf("function");
    act(() => seek?.({ action: "seekto", seekTime: 60, fastSeek: true }));
    expect(screen.getByRole("button", { name: "返回直播" })).toBeVisible();
    expect(rail()).toHaveValue("42000");

    act(() => seek?.({ action: "seekto", seekTime: 80, fastSeek: true }));

    expect(screen.getByText("跟随本地片段")).toBeVisible();
    expect(screen.queryByRole("button", { name: "返回直播" })).toBeNull();
    expect(rail()).toHaveValue("80000");
  } finally {
    support.mockRestore();
    if (mediaDescriptor) Object.defineProperty(navigator, "mediaSession", mediaDescriptor);
    else Reflect.deleteProperty(navigator, "mediaSession");
    if (pipDescriptor) Object.defineProperty(document, "pictureInPictureElement", pipDescriptor);
    else Reflect.deleteProperty(document, "pictureInPictureElement");
  }
});

it("播放器快捷键避开搜索框，记住本场有效位置、倍速与音量", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: "session",
    items: [{ kind: "VIDEO", segment_id: "rec", start_ms: 0, end_ms: 60000 }],
  };
  const page = (
    <LiveWorkbench
      session={{ ...session, recording_state: "STOPPED", ended_at: session.detected_at }}
      segments={[first]}
      timeline={timeline}
      playback={playback}
    />
  );
  const view = render(page);
  const rail = () => screen.getByLabelText("会话回放位置");
  fireEvent.keyDown(screen.getByLabelText("搜索整场逐字稿"), { key: "ArrowRight" });
  expect(rail()).toHaveValue("0");
  fireEvent.keyDown(window, { key: "ArrowRight" });
  expect(rail()).toHaveValue("5000");
  fireEvent.keyDown(window, { key: "ArrowLeft" });
  expect(rail()).toHaveValue("0");
  fireEvent.keyDown(window, { key: "m" });
  expect(screen.getByLabelText("取消静音")).toBeVisible();
  fireEvent.keyDown(window, { key: "f" });
  expect(screen.getByLabelText("退出全屏")).toBeVisible();
  const video = screen.getByLabelText("录像播放器");
  const play = vi.fn();
  Object.defineProperty(video, "play", { value: play });
  fireEvent.keyDown(window, { key: " " });
  expect(play).toHaveBeenCalledOnce();
  fireEvent.change(screen.getByLabelText("播放速度"), { target: { value: "1.5" } });
  fireEvent.change(screen.getByLabelText("音量"), { target: { value: "0.45" } });
  fireEvent.timeUpdate(video, { target: { currentTime: 12.35 } });
  view.unmount();
  render(page);
  expect(rail()).toHaveValue("12350");
  expect(screen.getByLabelText("播放速度")).toHaveValue("1.5");
  expect(screen.getByLabelText("音量")).toHaveValue("0.45");
});

it("直播默认静音不写入用户选择，手动取消后跨重连和重新挂载仍保持未静音", () => {
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  try {
    const page = (run_id: string) => (
      <LiveWorkbench
        session={session}
        segments={[first]}
        timeline={timeline}
        playback={livePlayback(run_id)}
      />
    );
    const view = render(page("run-a"));
    expect(screen.getByLabelText("取消静音")).toBeVisible();
    expect(screen.getByLabelText("录像播放器")).toHaveProperty("muted", true);
    expect(window.localStorage.getItem("finintel.live.muted")).toBeNull();

    fireEvent.click(screen.getByLabelText("取消静音"));
    expect(screen.getByLabelText("静音")).toBeVisible();
    expect(screen.getByLabelText("录像播放器")).toHaveProperty("muted", false);
    expect(window.localStorage.getItem("finintel.live.muted")).toBe("0");

    view.rerender(page("run-b"));
    expect(screen.getByLabelText("静音")).toBeVisible();
    expect(screen.getByLabelText("录像播放器")).toHaveProperty("muted", false);
    expect(window.localStorage.getItem("finintel.live.muted")).toBe("0");

    view.unmount();
    render(page("run-c"));
    expect(screen.getByLabelText("静音")).toBeVisible();
    expect(screen.getByLabelText("录像播放器")).toHaveProperty("muted", false);
  } finally {
    support.mockRestore();
  }
});

it("尚无用户选择时，稍后出现的直播窗口仍默认静音", () => {
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  try {
    const archived: ApiSchemas["LivePlayback"] = {
      session_id: session.id,
      items: [{ kind: "VIDEO", segment_id: "rec", start_ms: 0, end_ms: 40_000 }],
    };
    const page = (available: boolean) => (
      <LiveWorkbench
        session={session}
        segments={[first]}
        timeline={timeline}
        playback={
          available
            ? {
                ...archived,
                live: { run_id: "run", start_ms: 40_000, end_ms: 80_000 },
              }
            : archived
        }
      />
    );
    const view = render(page(false));
    expect(screen.getByLabelText("静音")).toBeVisible();
    view.rerender(page(true));
    expect(screen.getByLabelText("取消静音")).toBeVisible();
    expect(screen.getByLabelText("录像播放器")).toHaveProperty("muted", true);
    expect(window.localStorage.getItem("finintel.live.muted")).toBeNull();
  } finally {
    support.mockRestore();
  }
});

it("用户主动静音会持久化，并覆盖历史回放的默认未静音", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "rec", start_ms: 0, end_ms: 60_000 }],
  };
  const page = (
    <LiveWorkbench
      session={{ ...session, recording_state: "STOPPED", ended_at: session.detected_at }}
      segments={[first]}
      timeline={timeline}
      playback={playback}
    />
  );
  const view = render(page);
  expect(screen.getByLabelText("静音")).toBeVisible();
  fireEvent.click(screen.getByLabelText("静音"));
  expect(screen.getByLabelText("取消静音")).toBeVisible();
  expect(window.localStorage.getItem("finintel.live.muted")).toBe("1");

  view.unmount();
  render(page);
  expect(screen.getByLabelText("取消静音")).toBeVisible();
});

it("音量滑块到零保存静音选择，调回正数保存未静音", () => {
  render(
    <LiveWorkbench
      session={{ ...session, recording_state: "STOPPED", ended_at: session.detected_at }}
      segments={[first]}
      timeline={timeline}
      playback={{
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: "rec", start_ms: 0, end_ms: 60_000 }],
      }}
    />,
  );
  const volume = screen.getByLabelText("音量");
  expect(volume).toBeVisible();
  expect(volume).not.toHaveClass("hidden");
  expect(volume).toHaveAttribute("aria-valuetext", "100%");
  fireEvent.change(volume, { target: { value: "0" } });
  expect(screen.getByLabelText("取消静音")).toBeVisible();
  expect(volume).toHaveAttribute("aria-valuetext", "0%（已静音）");
  expect(window.localStorage.getItem("finintel.live.muted")).toBe("1");

  fireEvent.change(volume, { target: { value: "0.6" } });
  expect(screen.getByLabelText("静音")).toBeVisible();
  expect(volume).toHaveAttribute("aria-valuetext", "60%");
  expect(window.localStorage.getItem("finintel.live.muted")).toBe("0");
  expect(window.localStorage.getItem("finintel.live.volume")).toBe("0.6");
});

it("浏览器阻止有声自动播放时保持未静音并提示点击播放", async () => {
  window.localStorage.setItem("finintel.live.muted", "0");
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  try {
    render(
      <LiveWorkbench
        session={session}
        segments={[]}
        timeline={null}
        playback={livePlayback("run")}
      />,
    );
    const video = screen.getByLabelText("录像播放器");
    Object.defineProperty(video, "play", {
      configurable: true,
      value: vi.fn(() => Promise.reject(new DOMException("Autoplay blocked", "NotAllowedError"))),
    });
    fireEvent.loadedMetadata(video);
    expect(await screen.findByText("浏览器阻止了有声自动播放，请点击播放继续。")).toBeVisible();
    expect(screen.getByLabelText("静音")).toBeVisible();
    expect(window.localStorage.getItem("finintel.live.muted")).toBe("0");
  } finally {
    support.mockRestore();
  }
});

it("画中画只操作正在显示的录像，退出调用浏览器接口", async () => {
  const user = userEvent.setup();
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "rec", start_ms: 0, end_ms: 60000 }],
  };
  const enter = vi.fn().mockResolvedValue({});
  const exit = vi.fn().mockResolvedValue(undefined);
  const keys = ["pictureInPictureEnabled", "pictureInPictureElement", "exitPictureInPicture"];
  const previous = keys.map((key) => Object.getOwnPropertyDescriptor(document, key));
  try {
    Object.defineProperty(document, "pictureInPictureEnabled", { value: true, configurable: true });
    render(
      <LiveWorkbench
        session={session}
        segments={[first]}
        timeline={timeline}
        playback={playback}
      />,
    );
    const video = screen.getByLabelText("录像播放器");
    Object.defineProperty(video, "requestPictureInPicture", { value: enter });
    const controls = [
      screen.getByRole("button", { name: "播放" }),
      screen.getByText("会话位置"),
      screen.getByRole("button", { name: "字幕" }),
      screen.getByRole("button", { name: "静音" }),
      screen.getByLabelText("播放速度"),

      screen.getByLabelText("全屏"),
    ];
    for (let i = 1; i < controls.length; i++) {
      const previousControl = controls[i - 1];
      const control = controls[i];
      if (!previousControl || !control) throw new Error("播放器控件缺失");
      expect(
        previousControl.compareDocumentPosition(control) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    }
    expect(screen.queryByLabelText("画中画")).toBeNull();
    await user.click(screen.getByRole("button", { name: "更多播放选项" }));
    await user.click(screen.getByLabelText("画中画"));
    expect(enter).toHaveBeenCalledOnce();
    Object.defineProperty(document, "pictureInPictureElement", {
      value: video,
      configurable: true,
    });
    Object.defineProperty(document, "exitPictureInPicture", { value: exit, configurable: true });
    expect(screen.queryByLabelText("画中画")).toBeNull();
    await user.click(screen.getByRole("button", { name: "更多播放选项" }));
    await user.click(screen.getByLabelText("画中画"));
    expect(exit).toHaveBeenCalledOnce();
  } finally {
    keys.forEach((key, i) => {
      const descriptor = previous[i];
      if (descriptor) Object.defineProperty(document, key, descriptor);
      else Reflect.deleteProperty(document, key);
    });
  }
});

it("已有其他画中画时先关闭旧小窗再切换到当前直播源", async () => {
  const user = userEvent.setup();
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [],
    live: { run_id: "run", start_ms: 0, end_ms: 60_000 },
  };
  const calls: string[] = [];
  const exit = vi.fn(() => {
    calls.push("exit");
    return Promise.resolve();
  });
  const enter = vi.fn(() => {
    calls.push("enter");
    return Promise.resolve({});
  });
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  const keys = ["pictureInPictureEnabled", "pictureInPictureElement", "exitPictureInPicture"];
  const previous = keys.map((key) => Object.getOwnPropertyDescriptor(document, key));
  try {
    const other = document.createElement("video");
    Object.defineProperty(document, "pictureInPictureEnabled", { value: true, configurable: true });
    Object.defineProperty(document, "pictureInPictureElement", {
      value: other,
      configurable: true,
    });
    Object.defineProperty(document, "exitPictureInPicture", { value: exit, configurable: true });
    render(
      <LiveWorkbench session={session} segments={[]} timeline={timeline} playback={playback} />,
    );
    const video = screen.getByLabelText("录像播放器");
    Object.defineProperty(video, "requestPictureInPicture", { value: enter, configurable: true });
    expect(screen.queryByLabelText("画中画")).toBeNull();
    await user.click(screen.getByRole("button", { name: "更多播放选项" }));
    await user.click(screen.getByLabelText("画中画"));
    expect(calls).toEqual(["exit", "enter"]);
  } finally {
    support.mockRestore();
    keys.forEach((key, i) => {
      const descriptor = previous[i];
      if (descriptor) Object.defineProperty(document, key, descriptor);
      else Reflect.deleteProperty(document, key);
    });
  }
});

it("页面与进度条方向键共用 5 秒和 Shift 30 秒，起点保留真实首片边界", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    playback_origin_ms: 8000,
    items: [
      { kind: "GAP", start_ms: 0, end_ms: 8000, segment_id: null, gap_cause: "CAPTURE_PAUSE" },
      { kind: "VIDEO", start_ms: 8000, end_ms: 99000, segment_id: "rec" },
    ],
  };
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />);
  const rail = screen.getByRole("slider", { name: "会话回放位置" });
  expect(rail).toHaveValue("8000");
  fireEvent.keyDown(window, { key: "ArrowRight", shiftKey: true });
  expect(rail).toHaveValue("38000");
  fireEvent.keyDown(rail, { key: "ArrowRight" });
  expect(rail).toHaveValue("43000");
  fireEvent.keyDown(rail, { key: "ArrowLeft", shiftKey: true });
  expect(rail).toHaveValue("13000");
  fireEvent.keyDown(window, { key: "ArrowLeft", shiftKey: true });
  expect(rail).toHaveValue("8000");
});

it("输入、组词、选区及浏览器组合键均不会误触播放器步进与静音", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "rec", start_ms: 0, end_ms: 90000 }],
  };
  render(
    <LiveWorkbench session={session} segments={[first]} timeline={null} playback={playback} />,
  );
  const rail = screen.getByRole("slider", { name: "会话回放位置" });
  for (const target of [
    screen.getByLabelText("搜索整场逐字稿"),
    screen.getByLabelText("播放速度"),
    screen.getByLabelText("音量"),
  ]) {
    fireEvent.keyDown(target, { key: "ArrowRight", shiftKey: true });
  }
  const panel = document.createElement("div");
  panel.setAttribute("data-reading-panel", "transcript");
  document.body.append(panel);
  try {
    fireEvent.keyDown(panel, { key: "ArrowRight", shiftKey: true });
    fireEvent.keyDown(panel, { key: "m" });
  } finally {
    panel.remove();
  }
  for (const target of [window, rail]) {
    for (const options of [
      { ctrlKey: true },
      { metaKey: true },
      { altKey: true },
      { isComposing: true },
      { keyCode: 229 },
    ]) {
      fireEvent.keyDown(target, { key: "ArrowRight", ...options });
    }
  }
  fireEvent.keyDown(window, { key: "M", shiftKey: true });
  fireEvent.keyDown(window, { key: "m", isComposing: true });
  expect(screen.getByLabelText("静音")).toBeVisible();
  const selection = window.getSelection();
  try {
    selection?.selectAllChildren(screen.getByRole("button", { name: "逐字稿" }));
    expect(selection?.isCollapsed).toBe(false);
    fireEvent.keyDown(rail, { key: "ArrowRight", shiftKey: true });
    fireEvent.keyDown(window, { key: "ArrowRight" });
    expect(rail).toHaveValue("0");
  } finally {
    selection?.removeAllRanges();
  }
});

it("回看最高 3 倍，追上本地直播同步位置仅恢复本次原速，画面不重建", () => {
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  try {
    const page = (end: number) => (
      <LiveWorkbench
        session={session}
        segments={[]}
        timeline={null}
        playback={livePlayback("live", end)}
      />
    );
    localStorage.setItem("finintel.live.rate", "1.75");
    const view = render(page(80_000));
    const rail = screen.getByRole("slider", { name: "会话回放位置" });
    fireEvent.change(rail, { target: { value: "20000" } });
    const speed = screen.getByRole("combobox", { name: "播放速度" });
    const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
    expect(speed).toHaveValue("1");
    expect(video.playbackRate).toBe(1);
    const rates = ["0.5", "1", "1.5", "2", "3"];
    expect(
      within(speed)
        .getAllByRole("option")
        .map((option) => option.getAttribute("value")),
    ).toEqual(rates);
    for (const rate of rates) {
      fireEvent.change(speed, { target: { value: rate } });
      expect(video.playbackRate).toBe(Number(rate));
    }
    fireEvent.playing(video);
    // 边界增长到 86 秒，18 秒预留后实际跟随目标为 68 秒。
    view.rerender(page(86_000));
    fireEvent.timeUpdate(video, { target: { currentTime: 63 } });
    expect(video.playbackRate).toBe(3);
    fireEvent.timeUpdate(video, { target: { currentTime: 68 } });
    expect(video.playbackRate).toBe(1);
    expect(screen.getByLabelText("录像播放器")).toBe(video);
    expect(video.currentTime).toBe(68);
    expect(speed).toHaveValue("1");
    expect(rail).toHaveValue("68000");
    expect(localStorage.getItem("finintel.live.rate")).toBe("3");
    fireEvent.change(rail, { target: { value: "40000" } });
    expect(speed).toHaveValue("3");
    fireEvent.click(screen.getByRole("button", { name: "返回直播" }));
    expect(screen.queryByLabelText("播放速度")).toBeNull();
    expect(screen.getByLabelText<HTMLVideoElement>("录像播放器").playbackRate).toBe(1);
  } finally {
    support.mockRestore();
  }
});

it("历史录像尾部即使加速也不触发直播追上逻辑", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "rec", start_ms: 0, end_ms: 60000 }],
  };
  render(
    <LiveWorkbench
      session={{ ...session, recording_state: "STOPPED" }}
      segments={[]}
      timeline={null}
      playback={playback}
    />,
  );
  const speed = screen.getByRole("combobox", { name: "播放速度" });
  const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
  fireEvent.change(speed, { target: { value: "3" } });
  fireEvent.playing(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 59 } });
  expect(video.playbackRate).toBe(3);
  expect(speed).toHaveValue("3");
});

it.each([
  [2, "网络"],
  [3, "解码"],
  [4, "格式"],
] as const)("录像原生错误 %i 无 HTTP 凭据时不推断登录失效", (code, reason) => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 30000 }],
  };
  render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />);
  const fail = () => {
    const video = screen.getByLabelText("录像播放器");
    Object.defineProperty(video, "error", { value: { code }, configurable: true });
    fireEvent.error(video);
  };
  fail();
  if (code !== 3) {
    expect(screen.queryByRole("alert")).toBeNull();
    fail();
  }
  const message = screen.getByRole("alert");
  expect(message).toHaveTextContent(reason);
  expect(message).not.toHaveTextContent(/登录|权限|总结/);
  expect(within(message).getByRole("button", { name: "重试录像播放" })).toBeVisible();
});

it("播放已开始后，先前的自动播放拒绝不会覆盖当前播放状态", async () => {
  window.localStorage.setItem("finintel.live.muted", "0");
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  let refuse!: (reason: unknown) => void;
  const pending = new Promise<void>((_, reject) => {
    refuse = reject;
  });
  try {
    render(
      <LiveWorkbench
        session={session}
        segments={[]}
        timeline={null}
        playback={livePlayback("run")}
      />,
    );
    const video = screen.getByLabelText("录像播放器");
    const play = vi.fn(() => pending);
    Object.defineProperty(video, "play", { configurable: true, value: play });
    fireEvent.loadedMetadata(video);
    expect(play).toHaveBeenCalledOnce();
    fireEvent.playing(video);
    await act(async () => {
      refuse(new DOMException("Autoplay blocked", "NotAllowedError"));
      await pending.catch(() => undefined);
    });
    expect(screen.queryByText(/浏览器阻止了有声自动播放/)).toBeNull();
    expect(screen.getByRole("button", { name: "暂停" })).toBeVisible();
  } finally {
    support.mockRestore();
  }
});

it.each(["切片", "卸载"])("等待退出前一个画中画时%s，不再调用已失效的视频", async (action) => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 10000 },
      { kind: "VIDEO", segment_id: "b", start_ms: 10000, end_ms: 30000 },
    ],
  };
  let finish!: () => void;
  const gate = new Promise<void>((resolve) => {
    finish = resolve;
  });
  const exit = vi.fn(() => gate);
  const enter = vi.fn().mockResolvedValue({});
  const keys = ["pictureInPictureEnabled", "pictureInPictureElement", "exitPictureInPicture"];
  const previous = keys.map((key) => Object.getOwnPropertyDescriptor(document, key));
  try {
    Object.defineProperty(document, "pictureInPictureEnabled", { value: true, configurable: true });
    Object.defineProperty(document, "pictureInPictureElement", {
      value: document.createElement("video"),
      configurable: true,
    });
    Object.defineProperty(document, "exitPictureInPicture", { value: exit, configurable: true });
    const page = render(
      <LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />,
    );
    const video = screen.getByLabelText("录像播放器");
    Object.defineProperty(video, "requestPictureInPicture", { value: enter, configurable: true });
    fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
    fireEvent.click(screen.getByLabelText("画中画"));
    expect(exit).toHaveBeenCalledOnce();
    if (action === "卸载") page.unmount();
    else fireEvent.change(screen.getByLabelText("会话回放位置"), { target: { value: "17000" } });
    expect(video.isConnected).toBe(false);
    await act(async () => {
      finish();
      await gate;
    });
    expect(enter).not.toHaveBeenCalled();
  } finally {
    finish();
    keys.forEach((key, i) => {
      const descriptor = previous[i];
      if (descriptor) Object.defineProperty(document, key, descriptor);
      else Reflect.deleteProperty(document, key);
    });
  }
});

it.each(["全屏", "画中画"])("再次打开%s成功后忽略旧请求的迟到拒绝", async (kind) => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "rec", start_ms: 0, end_ms: 60000 }],
  };
  const full = kind === "全屏";
  const enabled = full ? "fullscreenEnabled" : "pictureInPictureEnabled";
  const previous = Object.getOwnPropertyDescriptor(document, enabled);
  let fail!: (reason: unknown) => void;
  const gate = new Promise<void>((_, reject) => {
    fail = reject;
  });
  const open = vi.fn().mockReturnValueOnce(gate).mockResolvedValue(undefined);
  try {
    Object.defineProperty(document, enabled, { value: true, configurable: true });
    render(<LiveWorkbench session={session} segments={[]} timeline={null} playback={playback} />);
    const video = screen.getByLabelText("录像播放器");
    const target = full ? video.parentElement : video;
    if (!target) throw new Error("应能找到播放器");
    Object.defineProperty(target, full ? "requestFullscreen" : "requestPictureInPicture", {
      value: open,
      configurable: true,
    });
    if (!full) fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
    fireEvent.click(screen.getByLabelText(kind));
    if (!full) fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
    fireEvent.click(screen.getByLabelText(kind));
    expect(open).toHaveBeenCalledTimes(2);
    await act(async () => {
      fail(new DOMException("blocked", "NotAllowedError"));
      await gate.catch(() => undefined);
    });
    expect(screen.queryByText(/无法全屏播放|暂时无法打开画中画/)).toBeNull();
  } finally {
    if (previous) Object.defineProperty(document, enabled, previous);
    else Reflect.deleteProperty(document, enabled);
  }
});
