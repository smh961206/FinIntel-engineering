import {
  act,
  within,
  fireEvent,
  render as rtlRender,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import type { ReactElement } from "react";
import type { ApiSchemas } from "../../api/client";
import { useLayoutStore } from "../../stores/layoutStore";
import { TabIdentityContext } from "../../stores/tabState";
import { LiveWorkbench } from "./LiveWorkbench";
import { playbackView } from "./playbackTime";

function render(ui: ReactElement) {
  const view = rtlRender(<MemoryRouter>{ui}</MemoryRouter>);
  return {
    ...view,
    rerender: (next: ReactElement) => view.rerender(<MemoryRouter>{next}</MemoryRouter>),
  };
}

const session: ApiSchemas["LiveSession"] = {
  id: "session",
  creator_id: "creator",
  content_id: "content",
  platform: "bilibili",
  // 本地窗口仍可跟随，但监控未确认在播。
  platform_state: "UNKNOWN",
  session_state: "ACTIVE",
  recording_state: "RECORDING",
  ai_state: "RUNNING",
  started_at: null,
  ended_at: null,
  recorded_ms: 123456,
  lag_ms: null,
  revision: 1,
  detected_at: "2026-12-17T00:00:00Z",
};
const first: ApiSchemas["TranscriptSegment"] = {
  id: "a",
  part_no: 1,
  sequence_no: 0,
  start_ms: 1100,
  end_ms: 31250,
  precision: "SEGMENT",
  raw_version_id: "raw",
  corrected_version_id: null,
  anchor_id: "anchor",
  text: "目标 A+B",
};
const last = {
  ...first,
  id: "b",
  sequence_no: 2,
  start_ms: 61500,
  end_ms: 88750,
  anchor_id: "next",
  text: "回顾",
};
const timeline: ApiSchemas["Timeline"] = {
  version_id: "v1",
  content_id: "content",
  entries: [
    {
      entry_key: "topic",
      position: 0,
      heading: "板块观察",
      summary: "市场表现",
      state: "OPEN",
      part_no: 1,
      start_ms: null,
      end_ms: null,
      anchor_ids: ["anchor"],
    },
  ],
  missing_ranges: [{ start_ms: 31250, end_ms: 61500, reason: "转写缺失" }],
};
function livePlayback(run_id: string, end_ms = 80_000): ApiSchemas["LivePlayback"] {
  return {
    session_id: session.id,
    items: [],
    live: { run_id, start_ms: 0, end_ms },
  };
}
it("分片按时间排序，搜索字面量，缺口及媒体限制明确展示", async () => {
  const user = userEvent.setup();
  render(<LiveWorkbench session={session} segments={[last, first]} timeline={timeline} />);
  expect(screen.getAllByRole("article")[0]).toHaveTextContent("目标");
  expect(
    within(screen.getByRole("region", { name: "主题时间轴" })).getByText("转写缺失"),
  ).toBeVisible();
  expect(screen.queryByRole("slider")).toBeNull();
  const input = screen.getByRole("searchbox");
  await user.type(input, "a+b");
  expect(screen.getByText("A+B").tagName).toBe("MARK");
  expect(screen.getByText("回顾")).toBeVisible();
});
it.each([
  [true, null, "跳到当前页末尾"],
  [true, session.detected_at, "跳到当前页末尾"],
  [false, session.detected_at, "跳到最后一段"],
  [false, null, "回到直播"],
] as const)("分页 %s、结束时间 %s 时回看不显示%s和统计栏", (hasMore, ended_at, label) => {
  render(
    <LiveWorkbench
      session={{ ...session, ended_at }}
      segments={[first]}
      timeline={timeline}
      hasMore={hasMore}
    />,
  );
  const panel = screen.getByLabelText("逐字稿分片");
  Object.defineProperty(panel, "scrollHeight", { value: 600 });
  fireEvent.scroll(panel, { target: { scrollTop: 90 } });
  expect(screen.queryByText(/正在回看|跟随最新内容|跟随已加载内容|已到本场末尾/)).toBeNull();
  expect(screen.queryByRole("button", { name: label })).toBeNull();
  expect(screen.queryByText(/^(?:1 段|1 个主题|1 处缺口)$/)).toBeNull();
  expect(screen.queryByRole("button", { name: /处逐字稿缺口|处时间轴缺口/ })).toBeNull();
  expect(screen.getByRole("searchbox")).toBeVisible();
});

it("直播详情左右分栏支持键盘、拖动调整并记住用户设置", () => {
  const view = render(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  let separator = screen.getByRole("separator", { name: "调整逐字稿与播放器宽度" });
  expect(separator).toHaveAttribute("aria-valuenow", "42");
  expect(within(separator).queryByTestId("split-divider-line")).toBeNull();
  const handle = within(separator).getByTestId("split-divider-handle");
  expect(handle).toHaveClass(
    "h-8",
    "w-4",
    "shrink-0",
    "absolute",
    "top-1/2",
    "left-0",
    "-translate-x-1/2",
    "-translate-y-1/2",
    "rounded-full",
    "border",
    "bg-surface",
  );
  const bars = within(handle).getAllByTestId("split-divider-bar");
  expect(bars).toHaveLength(2);
  for (const bar of bars) {
    expect(bar).toHaveClass("h-3", "w-0.5", "rounded-full", "bg-secondary/80");
  }
  expect(separator.querySelectorAll("svg")).toHaveLength(0);
  const layout = separator.parentElement;
  const reading = document.querySelector<HTMLElement>("[data-reading-panel]");
  if (!layout || !reading) throw new Error("缺少直播详情分栏");
  Object.defineProperty(layout, "clientWidth", { configurable: true, value: 1000 });
  Object.defineProperty(reading, "getBoundingClientRect", {
    configurable: true,
    value: () => ({ width: 420, left: 0, right: 420, top: 0, bottom: 500, height: 500 }),
  });

  fireEvent.keyDown(separator, { key: "ArrowRight" });
  expect(separator).toHaveAttribute("aria-valuenow", "44");
  expect(window.localStorage.getItem("finintel.live.split")).toBe("44");

  fireEvent.pointerDown(separator, { button: 0, pointerId: 1, clientX: 500 });
  fireEvent.pointerMove(separator, { pointerId: 1, clientX: 620 });
  fireEvent.pointerUp(separator, { pointerId: 1, clientX: 620 });
  expect(separator).toHaveAttribute("aria-valuenow", "54");
  expect(window.localStorage.getItem("finintel.live.split")).toBe("54");

  view.unmount();
  render(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  separator = screen.getByRole("separator", { name: "调整逐字稿与播放器宽度" });
  expect(separator).toHaveAttribute("aria-valuenow", "54");
  fireEvent.keyDown(separator, { key: "Home" });
  expect(separator).toHaveAttribute("aria-valuenow", "42");
});
it("向上回看暂停跟随，重复事件和修订不重复计数，滚到底恢复跟随", () => {
  const view = (segments: ApiSchemas["TranscriptSegment"][]) => (
    <LiveWorkbench session={session} segments={segments} timeline={timeline} />
  );
  const { rerender } = render(view([first]));
  const panel = screen.getByLabelText("逐字稿分片");
  Object.defineProperties(panel, { scrollHeight: { value: 600 }, clientHeight: { value: 100 } });
  fireEvent.scroll(panel, { target: { scrollTop: 90 } });
  rerender(view([first, { ...first, text: "已修订" }, last, last]));
  expect(screen.getByText("有 1 段新内容")).toHaveClass("sr-only");
  expect(screen.getByText("已修订")).toBeVisible();
  expect(screen.getAllByRole("article")).toHaveLength(2);
  expect(panel.scrollTop).toBe(90);
  fireEvent.scroll(panel, { target: { scrollTop: 500 } });
  expect(screen.queryByText(/段新内容/)).toBeNull();
  rerender(view([first, last, { ...last, id: "new" }]));
  expect(panel.scrollTop).toBe(600);
});
it("快照缺少回看分片时提示，不按时间猜测替代位置，原片恢复或手动关闭后清除", async () => {
  const user = userEvent.setup();
  const view = (segments: ApiSchemas["TranscriptSegment"][]) => (
    <LiveWorkbench session={session} segments={segments} timeline={timeline} />
  );
  const { rerender } = render(view([first, last]));
  const panel = screen.getByLabelText("逐字稿分片");
  Object.defineProperties(panel, { scrollHeight: { value: 600 }, clientHeight: { value: 100 } });
  const reading = screen.getByText(first.text).closest("article");
  if (!reading) throw new Error("缺少回看分片");
  reading.getBoundingClientRect = () => new DOMRect(0, -10, 300, 80);
  const next = screen.getByText(last.text).closest("article");
  if (!next) throw new Error("缺少下一分片");
  next.getBoundingClientRect = () => new DOMRect(0, 70, 300, 80);
  fireEvent.scroll(panel, { target: { scrollTop: 10 } });
  const replacement = { ...first, id: "other", anchor_id: "other", text: "同时间的其他分片" };
  const warning = /原回看分片不在当前逐字稿中/;
  rerender(view([replacement, last]));
  expect(screen.getByText(warning)).toBeVisible();
  expect(screen.getByText("有 1 段新内容")).toHaveClass("sr-only");
  expect(panel.scrollTop).toBe(10);
  rerender(view([first, last]));
  expect(screen.queryByText(warning)).toBeNull();
  const restored = screen.getByText(first.text).closest("article");
  if (!restored) throw new Error("未恢复回看分片");
  // 读者已经滚到下一段，原分片再被移除时不应重现旧提示。
  restored.getBoundingClientRect = () => new DOMRect(0, -90, 300, 80);
  next.getBoundingClientRect = () => new DOMRect(0, -10, 300, 80);
  rerender(view([last]));
  expect(screen.queryByText(warning)).toBeNull();
  rerender(view([]));
  expect(screen.getByText(warning)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "关闭分片提示" }));
  expect(screen.queryByText(warning)).toBeNull();
  expect(panel.scrollTop).toBe(600);
});
it("其他内容的时间轴不得串入", () => {
  const { rerender } = render(
    <LiveWorkbench session={session} segments={[last]} timeline={timeline} hasMore />,
  );
  rerender(
    <LiveWorkbench
      session={session}
      segments={[]}
      timeline={{ ...timeline, content_id: "another" }}
    />,
  );
  expect(screen.queryByText("板块观察")).not.toBeInTheDocument();
  expect(screen.getByText("时间轴数据不可用")).toBeVisible();
  expect(screen.getByText("暂无逐字稿")).toBeVisible();
});

it("时间轴可独立搜索、复制整场和单个主题", async () => {
  const user = userEvent.setup();
  render(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  await user.click(screen.getByRole("button", { name: "时间轴" }));
  const panel = within(screen.getByRole("region", { name: "主题时间轴" }));
  const search = panel.getByRole("searchbox", { name: "搜索整场时间轴" });
  await user.click(search);
  fireEvent.compositionStart(search);
  fireEvent.change(search, { target: { value: "板块" } });
  expect(panel.getByText("板块", { selector: "mark" })).not.toHaveAttribute("data-current");
  fireEvent.compositionEnd(search);
  expect(panel.getByText("板块", { selector: "mark" })).toHaveAttribute("data-current");
  await user.keyboard("{Escape}");
  await user.click(panel.getByRole("button", { name: "复制整场时间轴" }));
  expect(await navigator.clipboard.readText()).toContain("板块观察");
  expect(panel.queryByRole("button", { name: /查看逐字稿引用/ })).toBeNull();
  expect(screen.getByRole("button", { name: "复制主题和摘要" })).toBeVisible();
  await user.click(screen.getByText("板块观察"));
  expect(screen.getByRole("button", { name: "时间轴" })).toHaveAttribute("aria-pressed", "true");
});

it("时间轴按出现次数定位，组词按键不跳转，切页和直播更新保留命中与阅读位置", () => {
  const topic = timeline.entries[0];
  if (!topic) throw new Error("缺少主题样本");
  const entry = { ...topic, heading: "A+B", summary: "关注 a+b" };
  const view = (earlier: boolean) => (
    <LiveWorkbench
      session={session}
      segments={[first]}
      timeline={{
        ...timeline,
        entries: earlier
          ? [{ ...topic, heading: "A+B", entry_key: "early", position: -1 }, entry]
          : [entry],
      }}
    />
  );
  const { rerender } = render(view(false));
  const open = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
  open("时间轴");
  const input = screen.getByLabelText("搜索整场时间轴");
  fireEvent.compositionStart(input);
  fireEvent.change(input, { target: { value: "a+b" } });
  fireEvent.keyDown(input, { key: "Enter" });
  fireEvent.keyDown(input, { key: "Escape" });
  expect(input).toHaveValue("a+b");
  fireEvent.compositionEnd(input);
  fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
  expect(screen.getByText("1 / 2")).toBeVisible();
  fireEvent.keyDown(input, { key: "Enter" });
  const hit = screen.getByText("a+b", { selector: "mark" });
  expect(hit).toHaveAttribute("data-current");
  const panel = hit.closest<HTMLElement>(".app-scrollbar");
  if (!panel) throw new Error("缺少时间轴滚动区");
  Object.defineProperties(panel, { scrollHeight: { value: 800 }, clientHeight: { value: 120 } });
  panel.scrollTop = 150;
  open("逐字稿");
  open("时间轴");
  expect(panel.scrollTop).toBe(150);
  rerender(view(true));
  expect(screen.getByText("3 / 3")).toBeVisible();
  expect(hit).toHaveAttribute("data-current");
  expect(panel.scrollTop).toBe(150);
  open("清空时间轴搜索");
  expect(input).toHaveFocus();
  expect(panel.scrollTop).toBe(150);
  fireEvent.change(input, { target: { value: "未命中" } });
  panel.scrollTop = 360;
  fireEvent.keyDown(input, { key: "Escape" });
  expect(panel.scrollTop).toBe(150);
});

it("时间轴搜索期间回放跨主题只更新播放高亮，不抢滚动位置", () => {
  const topic = timeline.entries[0];
  if (!topic) throw new Error("缺少主题样本");
  render(
    <LiveWorkbench
      session={{ ...session, ended_at: session.detected_at }}
      segments={[first]}
      playback={{
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 10000 }],
      }}
      timeline={{
        ...timeline,
        entries: [
          { ...topic, start_ms: 0, end_ms: 3000 },
          {
            ...topic,
            entry_key: "next",
            position: 1,
            heading: "后续",
            start_ms: 3000,
            end_ms: 9000,
          },
        ],
      }}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  const next = screen.getByRole("button", { name: /^后续/ });
  const panel = next.closest<HTMLElement>(".app-scrollbar");
  if (!panel) throw new Error("缺少时间轴滚动区");
  Object.defineProperty(panel, "clientHeight", { value: 100 });
  panel.getBoundingClientRect = () => new DOMRect(0, 0, 300, 100);
  next.getBoundingClientRect = () => new DOMRect(0, 400, 300, 32);
  fireEvent.change(screen.getByLabelText("搜索整场时间轴"), { target: { value: "板块" } });
  panel.scrollTop = 80;
  const video = screen.getByLabelText("录像播放器");
  fireEvent.canPlay(video);
  fireEvent.playing(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 4 } });
  expect(next).toHaveAttribute("aria-current", "time");
  expect(panel.scrollTop).toBe(80);
  fireEvent.click(screen.getByRole("button", { name: "回到当前播放位置" }));
  expect(panel.scrollTop).toBe(463);
  expect(video).toHaveProperty("currentTime", 4);
  expect(screen.queryByRole("button", { name: "回到当前播放位置" })).toBeNull();
  expect(screen.getByText("板块", { selector: "mark" })).toHaveAttribute("data-current");
});

it("应用标签重载后分别恢复逐字稿和时间轴搜索，其他场次不沿用", () => {
  const view = (id: string) => (
    <TabIdentityContext value={"/live/" + id}>
      <LiveWorkbench key={id} session={{ ...session, id }} segments={[first]} timeline={timeline} />
    </TabIdentityContext>
  );
  const { rerender } = render(view("one"));
  const transcriptInput = () => screen.getByLabelText("搜索整场逐字稿");
  const timelineInput = () => screen.getByLabelText("搜索整场时间轴");
  fireEvent.change(transcriptInput(), { target: { value: "目标" } });
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  fireEvent.change(timelineInput(), { target: { value: "板块" } });
  rerender(view("two"));
  expect(transcriptInput()).toHaveValue("");
  expect(timelineInput()).toHaveValue("");
  rerender(view("one"));
  expect(transcriptInput()).toHaveValue("目标");
  expect(timelineInput()).toHaveValue("板块");
  expect(screen.getByText("板块", { selector: "mark" })).toHaveAttribute("data-current");
});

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

it("逐字稿匹配可按段前后循环，输入法确认不跳段，清空后仍在回看", async () => {
  const user = userEvent.setup();
  const lines = [first, { ...last, text: "目标二" }];
  render(<LiveWorkbench session={session} segments={lines} timeline={timeline} />);
  const input = screen.getByRole("searchbox");
  await user.type(input, "目标");
  expect(screen.getByText("1 / 2")).toHaveTextContent("匹配 1 / 2 处");
  const [one, two] = screen.getAllByRole("article");
  const activeHit = () => document.querySelector<HTMLElement>('[data-active-search-hit="true"]');
  expect(one).toContainElement(activeHit());
  expect(one).toHaveAttribute("aria-current", "false");
  fireEvent.keyDown(input, { key: "Enter", isComposing: true });
  expect(one).toContainElement(activeHit());
  await user.keyboard("{Enter}");
  expect(two).toContainElement(activeHit());
  await user.keyboard("{Shift>}{Enter}{/Shift}");
  expect(one).toContainElement(activeHit());
  await user.click(screen.getByRole("button", { name: "上一处匹配" }));
  expect(two).toContainElement(activeHit());
  expect(two).toHaveAttribute("aria-current", "false");
  await user.click(screen.getByRole("button", { name: "下一处匹配" }));
  expect(one).toContainElement(activeHit());
  await user.click(input);
  await user.keyboard("{Escape}");
  expect(input).toHaveValue("");
  expect(screen.queryByRole("button", { name: "下一处匹配" })).toBeNull();
  expect(screen.queryByText("正在回看")).toBeNull();
});

it("全文搜索逐处计数，同一小段内可切换多次命中，取消后恢复原文", async () => {
  const user = userEvent.setup();
  render(
    <LiveWorkbench
      session={session}
      segments={[{ ...first, text: "下来起来下来" }, last]}
      timeline={null}
    />,
  );
  const search = screen.getByRole("searchbox");
  await user.type(search, "下来");
  const hits = screen.getAllByText("下来");
  expect(hits).toHaveLength(2);
  expect(hits[0]).toHaveAttribute("data-active-search-hit", "true");
  expect(hits[1]).not.toHaveAttribute("data-active-search-hit");
  expect(screen.getByText("回顾")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "下一处匹配" }));
  expect(screen.getByText("2 / 2")).toBeVisible();
  expect(hits[1]).toHaveAttribute("data-active-search-hit", "true");
  expect(hits[0]).not.toHaveAttribute("data-active-search-hit");
  await user.click(screen.getByRole("button", { name: "清空逐字稿搜索" }));
  expect(search).toHaveValue("");
  expect(screen.getByText("下来起来下来")).toBeVisible();
  expect(screen.getByText("回顾")).toBeVisible();
});

it("键盘切换与空状态返回保留搜索，清空后焦点回到输入框", async () => {
  const user = userEvent.setup();
  render(<LiveWorkbench session={session} segments={[first]} timeline={null} />);
  const input = screen.getByRole("searchbox");
  await user.type(input, "不存在");
  expect(screen.getByText("没有找到匹配的内容")).toBeVisible();
  const text = screen.getByRole("button", { name: "逐字稿" });
  const topics = screen.getByRole("button", { name: "时间轴" });
  text.focus();
  await user.keyboard("{ArrowRight}");
  expect(topics).toHaveFocus();
  expect(topics).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByRole("button", { name: "查看逐字稿" }));
  expect(text).toHaveFocus();
  expect(text).toHaveAttribute("aria-pressed", "true");
  expect(input).toHaveValue("不存在");
  await user.click(screen.getByRole("button", { name: "清空逐字稿搜索" }));
  expect(input).toHaveFocus();
  expect(input).toHaveValue("");
  expect(screen.getByText(first.text)).toBeVisible();
  expect(screen.queryByText("正在回看")).toBeNull();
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
  expect(slider).toHaveValue("4000");
  expect(screen.getByLabelText("录像播放器")).toHaveAttribute(
    "src",
    "/api/v1/live-sessions/session/playback/a",
  );
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("4000");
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

it("双栏按时间插入缺口，合并同段原因，不将分析缺失当作丢稿", async () => {
  const user = userEvent.setup();
  const entry = timeline.entries[0];
  if (!entry) throw new Error("缺少主题样本");
  const { container } = render(
    <LiveWorkbench
      session={session}
      segments={[first, last]}
      timeline={{
        ...timeline,
        entries: [
          { ...entry, start_ms: 1100 },
          { ...entry, start_ms: 61500, entry_key: "b", position: 1, heading: "新主题" },
        ],
        missing_ranges: [
          ...timeline.missing_ranges,
          ...timeline.missing_ranges,
          { start_ms: 50000, end_ms: 51000, reason: "分析缺失" },
        ],
      }}
    />,
  );
  expect(container.querySelector("aside")).toBeNull();
  const text = screen.getByLabelText("逐字稿分片");
  expect(text.children[1]).toHaveTextContent("转写缺失");
  expect(text.children[2]).toHaveTextContent(last.text);
  expect(within(text).queryByText("分析缺失")).toBeNull();
  const topics = screen.getByRole("region", { name: "主题时间轴" });
  expect(topics.textContent).toMatch(/板块观察.*转写缺失.*分析缺失.*新主题/);
  expect(within(topics).queryByRole("button", { name: /处时间轴缺口/ })).toBeNull();
  await user.type(screen.getByRole("searchbox"), "回顾");
  expect(within(text).getByText("转写缺失")).toBeVisible();
});
it("直播中尚无时间轴时说明约每 3～5 分钟生成一次主题更新", () => {
  render(<LiveWorkbench session={session} segments={[]} timeline={null} />);

  expect(screen.getByText("时间轴尚未生成")).toBeVisible();
  expect(screen.getByText("直播期间约每 3～5 分钟生成一次主题更新。")).toBeVisible();
  expect(screen.queryByText(/30 秒/)).toBeNull();
});
it("关场后没有可用逐字稿时，逐字稿和时间轴都说明输入终态", async () => {
  const user = userEvent.setup();
  render(
    <LiveWorkbench
      session={{
        ...session,
        session_state: "CLOSED",
        ended_at: session.detected_at,
        analysis_progress: {
          audio_bps: 3928,
          transcript_bps: 0,
          correction_bps: 0,
          timeline_bps: 0,
          summary_state: "UNAVAILABLE",
          summary_message: "已登记的音频未形成可用逐字稿，因此未生成整场总结。",
          task_id: null,
        },
      }}
      segments={[]}
      timeline={null}
    />,
  );

  await user.click(screen.getByRole("button", { name: "逐字稿" }));
  expect(screen.getByText("未形成可用逐字稿")).toBeVisible();
  expect(screen.getByText(/可能为静音、空识别或分片未完成/)).toBeVisible();

  await user.click(screen.getByRole("button", { name: "时间轴" }));
  expect(screen.getByText("未生成时间轴")).toBeVisible();
  expect(screen.getByText(/没有可用于生成主题时间轴/)).toBeVisible();
});
it("无稿时隐藏搜索、计数和回看按钮，可从进度条选择缺口并显示自然时长", async () => {
  const user = userEvent.setup();
  render(
    <LiveWorkbench
      session={{ ...session, ended_at: session.detected_at }}
      segments={[]}
      timeline={null}
      playback={{
        session_id: session.id,
        items: [
          { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 20066 },
          {
            kind: "GAP",
            segment_id: null,
            start_ms: 20066,
            end_ms: 523030,
            gap_precision: "WALL_CLOCK_ESTIMATE",
            gap_cause: "CAPTURE_PAUSE",
          },
        ],
      }}
    />,
  );
  expect(screen.queryByRole("searchbox")).toBeNull();
  expect(screen.queryByText("0 / 0 段")).toBeNull();
  expect(screen.getByText("时间轴尚未生成")).toBeVisible();
  const marker = screen.getByRole("button", {
    name: /录制暂停 · 00:00:20.066 – 00:08:43.030 · 约 8 分 23 秒/,
  });
  marker.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("20066");
  expect(screen.getByText(/按本机时钟估算，缺失约 8 分 23 秒/)).toBeVisible();
  expect(screen.queryByText("跳到最后一段")).toBeNull();
});

it("直播窗口增长只移动直播端点，暂停回看保留位置，归档后仍按整场定位", () => {
  const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
  try {
    const view = (end: number | null) => (
      <LiveWorkbench
        session={session}
        segments={[]}
        timeline={null}
        playback={{
          session_id: session.id,
          items:
            end === null
              ? [{ kind: "VIDEO", segment_id: "file", start_ms: 0, end_ms: 100000 }]
              : [],
          live: end === null ? null : { run_id: "run", start_ms: 0, end_ms: end },
        }}
      />
    );
    const { rerender } = render(view(60000));
    const slider = screen.getByRole("slider", { name: "会话回放位置" });
    rerender(view(90000));
    expect(slider).toHaveValue("90000");
    fireEvent.change(slider, { target: { value: "21000" } });
    const video = screen.getByLabelText("录像播放器");
    fireEvent.timeUpdate(video, { target: { currentTime: 24.5 } });
    rerender(view(100000));
    expect(slider).toHaveValue("24500");
    expect(slider).toHaveAttribute("max", "100000");
    expect(screen.getByLabelText("录像播放器")).toBe(video);
    rerender(view(null));
    const file = screen.getByLabelText("录像播放器");
    Object.defineProperty(file, "duration", { value: 100 });
    fireEvent.loadedMetadata(file);
    expect(file).toHaveProperty("currentTime", 24.5);
    expect(screen.queryByRole("button", { name: "返回直播" })).toBeNull();
  } finally {
    support.mockRestore();
  }
});

it("时间轴时间和正文均定位主题录像，播放高亮遵守分片边界和录像缺口", async () => {
  const user = userEvent.setup();
  const entry = timeline.entries[0];
  if (!entry) throw new Error("缺少主题样本");
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 4000 },
      { kind: "GAP", segment_id: null, start_ms: 4000, end_ms: 6000 },
      { kind: "VIDEO", segment_id: "b", start_ms: 6000, end_ms: 10000 },
    ],
  };
  const topic = { ...entry, start_ms: 1250, end_ms: 3000 };
  render(
    <LiveWorkbench
      session={session}
      playback={playback}
      segments={[
        { ...first, end_ms: 3000 },
        { ...last, start_ms: 3000, end_ms: 6300 },
      ]}
      timeline={{ ...timeline, entries: [topic] }}
    />,
  );
  const tabs = within(screen.getByRole("group", { name: "切换工作区" }));
  const transcript = tabs.getByRole("button", { name: "逐字稿" });
  const topics = tabs.getByRole("button", { name: "时间轴" });
  transcript.focus();
  await user.keyboard("{Home}");
  expect(topics).toHaveFocus();
  await user.keyboard("{End}");
  expect(transcript).toHaveFocus();
  await user.click(topics);
  const seek = screen.getByRole("button", { name: "定位主题录像 00:00:01" });
  expect(seek).toHaveTextContent("00:01");
  expect(seek).toHaveAttribute("title", "定位录像 · 00:00:01.250 – 00:00:03");
  await user.click(seek);
  expect(topics).toHaveAttribute("aria-pressed", "true");
  const slider = () => screen.getByRole("slider", { name: "会话回放位置" });
  expect(slider()).toHaveValue("1250");
  const body = screen.getByRole("button", { name: /^板块观察/ });
  expect(body).toHaveAttribute("aria-current", "time");
  for (const text of ["板块观察", "市场表现"]) {
    fireEvent.change(slider(), { target: { value: "3100" } });
    expect(slider()).toHaveValue("3100");
    await user.click(within(body).getByText(text));
    expect(topics).toHaveAttribute("aria-pressed", "true");
    expect(slider()).toHaveValue("1250");
  }
  await user.click(transcript);
  expect(transcript).toHaveFocus();
  const [one, two] = screen.getAllByRole("article");
  expect(one).toHaveAttribute("aria-current", "time");
  fireEvent.timeUpdate(screen.getByLabelText("录像播放器"), { target: { currentTime: 3 } });
  expect(one).toHaveAttribute("aria-current", "false");
  expect(two).toHaveAttribute("aria-current", "time");
  expect(body).not.toHaveAttribute("aria-current");
  fireEvent.change(slider(), { target: { value: "4100" } });
  expect(two).toHaveAttribute("aria-current", "false");
});

it("播放进度双向联动，手动滚动优先，返回按钮和五秒静止恢复跟随", async () => {
  vi.useFakeTimers();
  try {
    const playback: ApiSchemas["LivePlayback"] = {
      session_id: session.id,
      items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 10000 }],
    };
    const middle = {
      ...first,
      id: "middle",
      sequence_no: 1,
      start_ms: 3000,
      end_ms: 6000,
      text: "中段",
    };
    const tail = { ...last, start_ms: 6000, end_ms: 9000 };
    render(
      <LiveWorkbench
        session={{ ...session, ended_at: session.detected_at }}
        segments={[{ ...first, end_ms: 3000 }, middle, tail]}
        playback={playback}
        timeline={null}
      />,
    );
    const panel = screen.getByLabelText("逐字稿分片");
    Object.defineProperties(panel, { clientHeight: { value: 100 }, scrollHeight: { value: 600 } });
    panel.getBoundingClientRect = () => new DOMRect(0, 0, 300, 100);
    const rows = [first.text, middle.text, tail.text].map((name, i) => {
      const row = screen.getByRole("button", { name });
      row.getBoundingClientRect = () => new DOMRect(0, i * 150 - panel.scrollTop, 200, 24);
      return row;
    });
    const slider = screen.getByRole("slider", { name: "会话回放位置" });
    const returnButton = () => screen.getByRole("button", { name: "回到当前播放位置" });
    // 已经完全可见、但在正文下半部的句子也应向上对齐。
    panel.scrollTop = 90;
    fireEvent.change(slider, { target: { value: "3500" } });
    expect(rows[1]?.getBoundingClientRect().top).toBeLessThanOrEqual(34);
    expect(panel.scrollTop).toBeGreaterThan(90);
    fireEvent.change(slider, { target: { value: "6200" } });
    expect(rows[2]).toHaveAttribute("data-playing-transcript", "true");
    expect(panel.scrollTop).toBeGreaterThan(200);
    expect(screen.queryByRole("button", { name: "回到当前播放位置" })).toBeNull();

    fireEvent.scroll(panel, { target: { scrollTop: 0 } });
    expect(returnButton()).toBeVisible();
    fireEvent.change(slider, { target: { value: "3500" } });
    expect(rows[1]).toHaveAttribute("data-playing-transcript", "true");
    expect(panel.scrollTop).toBe(0);
    await act(() => vi.advanceTimersByTimeAsync(4000));
    fireEvent.scroll(panel, { target: { scrollTop: 5 } });
    await act(() => vi.advanceTimersByTimeAsync(4999));
    expect(panel.scrollTop).toBe(5);
    expect(returnButton()).toBeVisible();
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(panel.scrollTop).toBeGreaterThan(100);
    expect(slider).toHaveValue("3500");
    expect(screen.queryByRole("button", { name: "回到当前播放位置" })).toBeNull();

    fireEvent.scroll(panel, { target: { scrollTop: 0 } });
    fireEvent.click(returnButton());
    expect(panel.scrollTop).toBeGreaterThan(100);
    expect(slider).toHaveValue("3500");
    fireEvent.canPlay(screen.getByLabelText("录像播放器"));
    fireEvent.playing(screen.getByLabelText("录像播放器"));
    fireEvent.click(screen.getByRole("button", { name: tail.text }));
    expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("6000");
    expect(rows[2]).toHaveAttribute("data-playing-transcript", "true");
    expect(screen.getByRole("button", { name: "暂停" })).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it("搜索结果独立于播放高亮，浏览期间不抢播放位置，点击匹配句才定位录像", async () => {
  vi.useFakeTimers();
  try {
    const middle = {
      ...first,
      id: "middle",
      sequence_no: 2,
      start_ms: 3000,
      end_ms: 6000,
      text: "黄金观点。",
    };
    const tail = { ...last, sequence_no: 4, start_ms: 6000, end_ms: 9000, text: "黄金回顾。" };
    render(
      <LiveWorkbench
        session={{ ...session, ended_at: session.detected_at }}
        segments={[{ ...first, end_ms: 3000 }, middle, tail]}
        playback={{
          session_id: session.id,
          items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 10000 }],
        }}
        timeline={null}
      />,
    );
    const panel = screen.getByLabelText("逐字稿分片");
    Object.defineProperties(panel, { clientHeight: { value: 100 }, scrollHeight: { value: 600 } });
    panel.getBoundingClientRect = () => new DOMRect(0, 0, 300, 100);
    const rows = [first.text, middle.text, tail.text].map((name, i) => {
      const row = screen.getByRole("button", { name });
      row.getBoundingClientRect = () => new DOMRect(0, i * 150 - panel.scrollTop, 200, 24);
      return row;
    });
    const slider = screen.getByRole("slider", { name: "会话回放位置" });
    fireEvent.change(slider, { target: { value: "1500" } });
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "黄金" } });
    fireEvent.click(screen.getByRole("button", { name: "下一处匹配" }));
    expect(slider).toHaveValue("1500");
    expect(rows[0]).toHaveAttribute("data-playing-transcript", "true");
    expect(rows[2]).toHaveAttribute("aria-pressed", "false");
    expect(rows[2]?.querySelector('mark[data-active-search-hit="true"]')).toHaveTextContent("黄金");
    expect(rows[2]?.closest("[data-transcript-paragraph]")).not.toHaveAttribute("data-selected");
    fireEvent.scroll(panel, { target: { scrollTop: 275 } });
    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(panel.scrollTop).toBe(275);
    expect(screen.getByRole("button", { name: "回到当前播放位置" })).toBeVisible();
    const match = rows[2];
    if (!match) throw new Error("缺少当前搜索命中");
    fireEvent.click(match);
    expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("6000");
    expect(rows[2]).toHaveAttribute("data-playing-transcript", "true");
    expect(rows[2]).toHaveAttribute("aria-pressed", "true");
    expect(rows[0]).not.toHaveAttribute("data-playing-transcript");
  } finally {
    vi.useRealTimers();
  }
});

it("播放位置超过已加载文稿时逐页补载并高亮真实分片", () => {
  const load = vi.fn();
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 100000 }],
  };
  const view = (more: boolean) => (
    <LiveWorkbench
      session={session}
      segments={more ? [first] : [first, last]}
      playback={playback}
      timeline={null}
      hasMore={more}
      pagination={{
        cursor: more ? "next" : null,
        count: more ? 1 : 2,
        busy: false,
        failed: false,
        load,
      }}
    />
  );
  const { rerender } = render(view(true));
  fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
    target: { value: "62000" },
  });
  expect(load).toHaveBeenCalledTimes(1);
  rerender(view(true));
  expect(load).toHaveBeenCalledTimes(1);
  rerender(view(false));
  expect(screen.getByRole("button", { name: last.text })).toHaveAttribute(
    "data-playing-transcript",
    "true",
  );
});

it("时间未知或对应录像不可用时只展示时间", async () => {
  const user = userEvent.setup();
  render(
    <LiveWorkbench
      session={session}
      segments={[first, { ...last, start_ms: 3601000, end_ms: 3602500 }]}
      timeline={timeline}
      playback={{
        session_id: session.id,
        items: [
          { kind: "UNAVAILABLE", segment_id: null, start_ms: 0, end_ms: 4000 },
          { kind: "VIDEO", segment_id: "b", start_ms: 4000, end_ms: 6000 },
        ],
      }}
    />,
  );
  expect(screen.getByText("01:00:01")).toHaveAttribute("title", "01:00:01 – 01:00:02.500");
  expect(screen.getByText("时间未知")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "时间轴" }));
  expect(screen.getByRole("button", { name: /^板块观察/ })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
  await user.click(screen.getByText("板块观察"));
  expect(screen.getByRole("button", { name: "时间轴" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByRole("button", { name: /^定位(主题)?录像 / })).toBeNull();
});

it("复制按时间排序的已加载稿、单段原文和主题摘要，拒绝剪贴板时提供反馈", async () => {
  const user = userEvent.setup();
  render(<LiveWorkbench session={session} segments={[last, first, first]} timeline={timeline} />);
  await user.click(screen.getByRole("button", { name: "复制整场逐字稿" }));
  expect(await navigator.clipboard.readText()).toBe(first.text + "\n\n" + last.text);
  await user.type(screen.getByRole("searchbox"), "目标");
  const activeParagraph = screen.getByText("目标").closest("[data-transcript-paragraph]");
  if (!(activeParagraph instanceof HTMLElement)) throw new Error("缺少命中大段");
  await user.click(within(activeParagraph).getByRole("button", { name: "复制本段逐字稿" }));
  expect(await navigator.clipboard.readText()).toBe(first.text);
  await user.click(screen.getByRole("button", { name: "时间轴" }));
  const copy = screen.getByRole("button", { name: "复制主题和摘要" });
  await user.click(copy);
  expect(await navigator.clipboard.readText()).toBe("板块观察\n市场表现");
  expect(copy).toHaveTextContent("已复制");
  expect(screen.getByRole("button", { name: "时间轴" })).toHaveAttribute("aria-pressed", "true");
  const write = vi
    .spyOn(navigator.clipboard, "writeText")
    .mockRejectedValueOnce(new Error("无权限"));
  try {
    await user.click(copy);
    expect(copy).toHaveTextContent("请手动复制");
  } finally {
    write.mockRestore();
  }
});

it("无稿时能从空状态进入时间轴，搜索无结果可直接清空并恢复焦点", async () => {
  const user = userEvent.setup();
  const { rerender } = render(
    <LiveWorkbench session={session} segments={[]} timeline={timeline} />,
  );
  expect(screen.queryByRole("searchbox")).toBeNull();
  await user.click(screen.getByRole("button", { name: "查看时间轴" }));
  expect(screen.getByRole("button", { name: "时间轴" })).toHaveFocus();
  rerender(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  await user.click(screen.getByRole("button", { name: "逐字稿" }));
  const input = screen.getByRole("searchbox");
  await user.type(input, "找不到");
  await user.click(screen.getByRole("button", { name: "清空逐字稿搜索" }));
  expect(input).toHaveFocus();
  expect(input).toHaveValue("");
  expect(screen.getByText(first.text)).toBeVisible();
});

it("连续小段接排为大段，单击正文高亮并定位录像，搜索保留全文与连续段落", async () => {
  const user = userEvent.setup();
  const second = { ...last, sequence_no: 1, start_ms: first.end_ms, end_ms: 49000 };
  render(
    <LiveWorkbench
      session={session}
      timeline={null}
      segments={[second, first, first]}
      playback={{
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 50000 }],
      }}
    />,
  );
  expect(screen.getAllByText("说话人")).toHaveLength(1);
  const articles = screen.getAllByRole("article");
  expect(articles).toHaveLength(2);
  if (!articles[1]) throw new Error("连续分片未保留");
  const row = within(articles[1]);
  expect(screen.getByRole("button", { name: "定位录像 00:00:01" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "定位录像 00:00:31" })).toBeNull();
  await user.click(row.getByRole("button", { name: "回顾" }));
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("31250");
  expect(articles[1]).toHaveAttribute("aria-current", "time");
  expect(articles[0]).toHaveAttribute("aria-current", "false");
  expect(articles[1].closest("[data-transcript-paragraph]")).toHaveAttribute(
    "data-selected",
    "true",
  );
  await user.click(screen.getByRole("button", { name: "复制本段逐字稿" }));
  expect(await navigator.clipboard.readText()).toBe("回顾");
  await user.click(screen.getByRole("button", { name: "复制整场逐字稿" }));
  expect(await navigator.clipboard.readText()).toBe("目标 A+B\n\n回顾");
  await user.type(screen.getByRole("searchbox"), "回顾");
  expect(screen.getAllByText("说话人")).toHaveLength(1);
  expect(screen.getAllByRole("article")).toHaveLength(2);
  expect(articles[1]).toHaveAttribute("data-segment-id", second.id);
  expect(articles[1]).toHaveAttribute("aria-current", "time");
  expect(screen.getByText(first.text)).toBeVisible();
  expect(within(articles[1]).getByText("回顾").tagName).toBe("MARK");
});

it("空白小段和全空大段不可见，仍可选择无录像的非空小段", async () => {
  const user = userEvent.setup();
  const empty = {
    ...first,
    id: "empty",
    sequence_no: 1,
    start_ms: first.end_ms,
    end_ms: 50000,
    text: " \n\t ",
  };
  const { rerender } = render(
    <LiveWorkbench session={session} segments={[first, empty, last]} timeline={null} />,
  );
  expect(screen.getAllByRole("article")).toHaveLength(2);
  expect(screen.getAllByText("说话人")).toHaveLength(2);
  await user.click(screen.getByRole("button", { name: last.text }));
  expect(screen.getByText(last.text).closest("article")).toHaveAttribute("aria-current", "true");
  expect(screen.getByText(last.text).closest("[data-transcript-paragraph]")).toHaveAttribute(
    "data-selected",
    "true",
  );
  rerender(
    <LiveWorkbench session={session} segments={[empty, { ...last, text: "" }]} timeline={null} />,
  );
  expect(screen.queryByRole("article")).toBeNull();
  expect(screen.queryByText("说话人")).toBeNull();
  expect(screen.getByText("暂无逐字稿")).toBeVisible();
});

it("跨 ASR 完整句子和同片多句均使用真实分片起点，点击后高亮整句", async () => {
  const user = userEvent.setup();
  const firstLine = { ...first, text: "这个观点还没有", end_ms: 3000 };
  const second = {
    ...last,
    sequence_no: 1,
    start_ms: 3000,
    end_ms: 6000,
    text: "说完。另一个观点是黄金。再看白银。",
  };
  const { rerender } = render(
    <LiveWorkbench
      session={session}
      segments={[firstLine, second]}
      timeline={null}
      playback={{
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 10000 }],
      }}
    />,
  );
  const full = screen.getByRole("button", { name: "这个观点还没有说完。" });
  expect(screen.getByText("临时排版")).toBeVisible();
  const gold = screen.getByRole("button", { name: "另一个观点是黄金。" });
  const silver = screen.getByRole("button", { name: "再看白银。" });
  expect(screen.getAllByRole("article")).toHaveLength(3);
  expect(full).toHaveAttribute("data-source", String(first.start_ms));
  expect(gold).toHaveAttribute("data-source", "3000");
  expect(silver).toHaveAttribute("data-source", "3000");
  await user.click(silver);
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("3000");
  expect(silver).toHaveAttribute("data-playing-transcript", "true");
  expect(gold).not.toHaveAttribute("data-playing-transcript");
  await user.click(full);
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue(String(first.start_ms));
  expect(full).toHaveAttribute("data-playing-transcript", "true");
  // AI can divide at a semantic sentence boundary inside the same ASR fragment.
  const layout_version_id = "layout";
  rerender(
    <LiveWorkbench
      session={session}
      segments={[
        {
          ...firstLine,
          reading_breaks: {
            layout_version_id,
            source: "deterministic",
            sentence_ends: [],
            paragraph_ends: [],
            simulated: false,
          },
        },
        {
          ...second,
          reading_breaks: {
            layout_version_id,
            source: "model",
            sentence_ends: [3, 12, second.text.length],
            paragraph_ends: [3, second.text.length],
            simulated: false,
          },
        },
      ]}
      timeline={null}
      playback={{
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 10000 }],
      }}
    />,
  );
  expect(screen.getAllByText("说话人")).toHaveLength(2);
  const transcript = within(screen.getByLabelText("逐字稿分片"));
  expect(transcript.getByText("原文边界 · 模型分段")).toBeVisible();
  expect(
    transcript.getByRole("button", { name: "这个观点还没有说完。" }),
  ).toHaveAccessibleDescription("原文边界 · 模型分段");
  expect(transcript.getByText("模型分段")).toBeVisible();
  expect(transcript.queryByText("临时排版")).toBeNull();
  expect(transcript.getByText("这个观点还没有说完。")).toBeVisible();
  expect(transcript.getByText("另一个观点是黄金。")).toBeVisible();
  expect(transcript.getByText("再看白银。")).toBeVisible();
  await user.click(transcript.getByRole("button", { name: "复制本段逐字稿" }));
  expect(await navigator.clipboard.readText()).toBe("这个观点还没有说完。");
  await user.type(screen.getByRole("searchbox"), "模型分段");
  expect(screen.getByLabelText("逐字稿分片").querySelector("mark")).toBeNull();
});

it("首录前等待已从播放器时间原点扣除，句子时间与画面一致且仅复制文字", async () => {
  const user = userEvent.setup();
  const segment = { ...first, start_ms: 6000, end_ms: 9000, text: "第一句。第二句。" };
  render(
    <LiveWorkbench
      session={session}
      segments={[segment]}
      timeline={null}
      playback={{
        session_id: session.id,
        playback_origin_ms: 5000,
        items: [
          { kind: "GAP", segment_id: null, start_ms: 0, end_ms: 5000, gap_cause: "CAPTURE_PAUSE" },
          { kind: "VIDEO", segment_id: "v", start_ms: 5000, end_ms: 10000 },
        ],
      }}
    />,
  );
  expect(screen.getByRole("button", { name: "定位录像 00:00:01" })).toBeVisible();
  const second = screen.getByRole("button", { name: "第二句。" });
  expect(second).toHaveAttribute("data-source", "6000");
  expect(second).toHaveAttribute("title", "分片级时间 00:00:01 – 00:00:04 · 定位录像");
  await user.click(second);
  const slider = screen.getByRole("slider", { name: "会话回放位置" });
  expect(slider).toHaveValue("6000");
  expect(slider).toHaveAttribute("aria-valuetext", "00:00:01");
  await user.click(screen.getByRole("button", { name: "复制本段逐字稿" }));
  expect(await navigator.clipboard.readText()).toBe("第二句。");
});

it("段头、首句和同片后句在扣除等待后定位到实际发声起点", async () => {
  const user = userEvent.setup();
  const segment = {
    ...first,
    start_ms: 6000,
    end_ms: 11000,
    text: "第一句。第二句。",
    word_times: [
      { offset: 0, until: 1, start_ms: 6500, end_ms: 7500 },
      { offset: 4, until: 5, start_ms: 8200, end_ms: 9000 },
    ],
  };
  render(
    <LiveWorkbench
      session={session}
      segments={[segment]}
      timeline={null}
      playback={{
        session_id: session.id,
        playback_origin_ms: 5000,
        items: [
          { kind: "GAP", segment_id: null, start_ms: 0, end_ms: 5000, gap_cause: "CAPTURE_PAUSE" },
          { kind: "VIDEO", segment_id: "v", start_ms: 5000, end_ms: 11000 },
        ],
      }}
    />,
  );
  const video = () => screen.getByLabelText("录像播放器");
  const prepare = () => {
    Object.defineProperty(video(), "duration", { value: 6, configurable: true });
    fireEvent.loadedMetadata(video());
  };
  const firstSentence = screen.getByRole("button", { name: "第一句。" });
  const secondSentence = screen.getByRole("button", { name: "第二句。" });
  expect(firstSentence).toHaveAttribute("data-source", "6500");
  expect(secondSentence).toHaveAttribute("data-source", "8200");
  expect(firstSentence).toHaveAttribute("title", "句首估计 00:00:01.500 · 定位录像");
  expect(secondSentence).toHaveAttribute("title", "句首估计 00:00:03.200 · 定位录像");

  await user.click(screen.getByRole("button", { name: "定位录像 00:00:01" }));
  prepare();
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("6500");
  expect(video()).toHaveProperty("currentTime", 1.5);

  await user.click(secondSentence);
  prepare();
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("8200");
  expect(video()).toHaveProperty("currentTime", 3.2);
});

it("不跨分P、跳号、停顿、时间重叠或缺口折叠段头，长段落重新分组", () => {
  const next = { ...last, sequence_no: 1, start_ms: first.end_ms + 100, end_ms: 47000 };
  const view = (line: typeof first, gaps: ApiSchemas["Timeline"]["missing_ranges"] = []) => (
    <LiveWorkbench
      session={session}
      timeline={{ ...timeline, missing_ranges: gaps }}
      segments={[first, line]}
    />
  );
  const { rerender } = render(view(next));
  expect(screen.getAllByText("说话人")).toHaveLength(1);
  for (const patch of [
    { part_no: 2 },
    { sequence_no: 3 },
    { start_ms: 37000 },
    { start_ms: 31000 },
    { end_ms: 120000 },
    { text: "长".repeat(241) },
  ]) {
    rerender(view({ ...next, ...patch }));
    expect(screen.getAllByText("说话人")).toHaveLength(2);
  }
  rerender(view(next, [{ start_ms: 31250, end_ms: 31350, reason: "ASR_MISSING" }]));
  expect(screen.getAllByText("说话人")).toHaveLength(2);
  expect(within(screen.getByLabelText("逐字稿分片")).getByText("转写缺失")).toBeVisible();
});

it("整场搜索等待输入法结束，暂停、切页和清空期间不继续补载，迟到内容不顶替搜索词", async () => {
  const load = vi.fn();
  const user = userEvent.setup();
  const view = (more: boolean) => (
    <LiveWorkbench
      session={session}
      timeline={null}
      segments={more ? [first, last] : [first]}
      hasMore
      pagination={{
        load,
        cursor: more ? "next" : "first",
        count: more ? 2 : 1,
        busy: false,
        failed: false,
      }}
    />
  );
  const { rerender } = render(view(false));
  const search = screen.getByRole("searchbox");
  fireEvent.compositionStart(search);
  fireEvent.change(search, { target: { value: "回顾" } });
  await new Promise((resolve) => setTimeout(resolve, 350));
  expect(load).not.toHaveBeenCalled();
  fireEvent.compositionEnd(search);
  await user.click(screen.getByRole("button", { name: "暂停搜索" }));
  expect(screen.queryByText("没有找到匹配的内容")).toBeNull();
  await user.click(screen.getByRole("button", { name: "继续搜索" }));
  await vi.waitFor(() => expect(load).toHaveBeenCalledTimes(1));
  await user.click(screen.getByRole("button", { name: "时间轴" }));
  rerender(view(true));
  expect(search).toHaveValue("回顾");
  expect(load).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "逐字稿" }));
  await user.click(screen.getByRole("button", { name: "清空逐字稿搜索" }));
  expect(search).toHaveValue("");
  expect(screen.getAllByRole("article")).toHaveLength(2);
  expect(screen.queryByRole("button", { name: "暂停搜索" })).toBeNull();
});

it("复制纯文字时遇到剪贴板拒绝，可手动复制同一份文稿", async () => {
  const user = userEvent.setup();
  render(
    <LiveWorkbench
      session={session}
      timeline={null}
      segments={[{ ...first, start_ms: 3601000, end_ms: 3610000 }]}
    />,
  );
  const write = vi
    .spyOn(navigator.clipboard, "writeText")
    .mockRejectedValueOnce(new Error("无权限"));
  try {
    expect(screen.queryByRole("button", { name: /带时间戳|逐字稿复制选项/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: "复制本段逐字稿" }));
    const area = await screen.findByRole("textbox", { name: "待复制内容" });
    expect(area).toHaveValue("目标 A+B");
    expect(area).toHaveFocus();
    expect(area).toHaveProperty("selectionStart", 0);
    expect(area).toHaveProperty("selectionEnd", "目标 A+B".length);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  } finally {
    write.mockRestore();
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

it("逐字稿选区仅复制原文", async () => {
  const user = userEvent.setup();
  render(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  const range = document.createRange();
  const text = screen.getByText(first.text).firstChild;
  if (!text) throw Error("缺少正文");
  range.setStart(text, 0);
  range.setEnd(text, 2);
  const selection = window.getSelection();
  if (!selection) throw Error("选区不可用");
  selection.removeAllRanges();
  selection.addRange(range);
  fireEvent(document, new Event("selectionchange"));
  await user.click(screen.getByLabelText("复制选文"));
  expect(await navigator.clipboard.readText()).toBe("目标");
  expect(screen.queryByLabelText("复制引用")).toBeNull();
  selection.removeAllRanges();
});

it("正式总结生成期间显示加载引导，发布后自动由正式稿替换", () => {
  const ended: ApiSchemas["LiveSession"] = {
    ...session,
    platform_state: "OFFLINE",
    session_state: "CLOSED",
    recording_state: "STOPPED",
    ended_at: "2026-12-24T01:05:00Z",
    analysis_progress: {
      audio_bps: 10000,
      transcript_bps: 10000,
      correction_bps: 10000,
      timeline_bps: 9999,
      summary_state: "PROCESSING",
      summary_message: "正在生成分章和整场总结…",
      task_id: null,
    },
  };
  const topic = timeline.entries[0];
  if (!topic) throw Error("缺少时间轴测试主题");
  const liveTopics: ApiSchemas["Timeline"] = {
    ...timeline,
    entries: [
      {
        ...topic,
        entry_key: "first",
        position: 0,
        heading: "早盘主线",
        summary: "银行板块率先走强。",
        state: "CLOSED",
        start_ms: 65_000,
        end_ms: 245_000,
      },
    ],
  };
  const page = (summary?: ApiSchemas["LiveTranscriptSummary"]) => (
    <LiveWorkbench session={ended} segments={[first]} timeline={liveTopics} summary={summary} />
  );
  const view = render(page());
  expect(screen.queryByRole("article", { name: "下播速报" })).toBeNull();
  expect(
    within(screen.getByRole("region", { name: "整场总结" })).queryByText("银行板块率先走强。"),
  ).toBeNull();
  expect(screen.getByRole("heading", { name: "下播整场总结" })).toBeVisible();
  expect(screen.getByText("正在生成分章和整场总结…")).toBeVisible();
  expect(screen.queryByText(/可以先查看已发布的实时主题时间轴/)).toBeNull();
  expect(screen.getByRole("button", { name: "查看时间轴" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "查看逐字稿" })).toBeNull();

  view.rerender(
    page({
      session_id: session.id,
      content_id: session.content_id,
      version: "report-v1",
      partial: false,
      simulated: false,
      title: "正式总结",
      brief: { heading: "核心摘要", text: "正式稿已发布。", anchor_ids: ["anchor"] },
      sections: [],
      citations: [],
      gaps: [],
      transcribed_bps: 10000,
      task_id: null,
      limitations: [],
    }),
  );
  expect(screen.queryByText(/可以先查看已发布的实时主题时间轴/)).toBeNull();
  expect(screen.getByRole("heading", { name: "正式总结" })).toBeVisible();
  for (const name of ["总结", "时间轴", "逐字稿"]) {
    const tab = screen.getByRole("button", { name });
    fireEvent.click(tab);
    expect(tab).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: /回到顶部|滚至底部/ })).toBeNull();
  }
  fireEvent.keyDown(screen.getByRole("button", { name: "逐字稿" }), { key: "Home" });
  expect(screen.getByRole("button", { name: "总结" })).toHaveAttribute("aria-pressed", "true");
  fireEvent.keyDown(screen.getByRole("button", { name: "总结" }), { key: "End" });
  expect(screen.getByRole("button", { name: "逐字稿" })).toHaveAttribute("aria-pressed", "true");
});

it("阅读区不再展示任务提示，保留已有正文", async () => {
  const user = userEvent.setup();
  const detail: ApiSchemas["LiveSession"] = {
    ...session,
    ai_state: "PARTIAL_SUCCESS",
    lag_ms: 93000,
    task_groups: [
      { kind: "live_segment.correct", state: "FAILED", count: 2, task_id: "a" },
      { kind: "live.topics", state: "RUNNING", count: 1, task_id: "b" },
    ],
  };
  render(<LiveWorkbench session={detail} segments={[first]} timeline={null} />);
  expect(screen.getByText(first.text)).toBeVisible();
  expect(screen.queryByText("校对失败记录（2 项）")).toBeNull();
  expect(screen.queryByText("本场 AI 延迟 93.0 秒")).toBeNull();
  await user.click(screen.getByRole("button", { name: "时间轴" }));
  expect(screen.queryByText("主题提取处理中")).toBeNull();
});

it("空稿阅读区不展示任务提示和正常延迟", () => {
  render(
    <LiveWorkbench
      session={{
        ...session,
        lag_ms: 90000,
        ai_state: "FAILED",
        task_groups: [
          { kind: "live_segment.asr", state: "PENDING", count: 1, task_id: "x" },
          { kind: "transcript.reading_layout", state: "PARTIAL_SUCCESS", count: 1, task_id: "y" },
        ],
      }}
      segments={[]}
      timeline={null}
    />,
  );
  expect(screen.queryByText("转写等待处理")).toBeNull();
  expect(screen.queryByText("排版部分完成记录")).toBeNull();
  expect(screen.queryByText(/AI 延迟|本场 AI/)).toBeNull();
});

it("阅读列表不插入断流，播放器仍标记缺口", async () => {
  const user = userEvent.setup();
  render(
    <LiveWorkbench
      session={session}
      segments={[first, last]}
      timeline={{
        ...timeline,
        missing_ranges: [
          ...timeline.missing_ranges,
          { start_ms: 40000, end_ms: 41000, reason: "MEDIA_GAP" },
        ],
      }}
      playback={{
        session_id: session.id,
        items: [
          { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 31250 },
          {
            kind: "GAP",
            segment_id: null,
            start_ms: 31250,
            end_ms: 61500,
            gap_cause: "DISCONNECT",
          },
          { kind: "VIDEO", segment_id: "b", start_ms: 61500, end_ms: 88750 },
        ],
      }}
    />,
  );
  const transcript = screen.getByLabelText("逐字稿分片");
  expect(within(transcript).queryByText("断流")).toBeNull();
  expect(within(transcript).getByText("转写缺失")).toBeVisible();
  expect(screen.getByRole("button", { name: /断流 ·/ })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "时间轴" }));
  const topics = screen.getByRole("region", { name: "主题时间轴" });
  expect(within(topics).queryByText("断流")).toBeNull();
  expect(within(topics).queryByText("MEDIA_GAP")).toBeNull();
  expect(within(topics).queryByText("录像缺口")).toBeNull();
  expect(within(topics).getByText("转写缺失")).toBeVisible();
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
      screen.getByRole("button", { name: "静音" }),
      screen.getByLabelText("播放速度"),
      screen.getByLabelText("画中画"),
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
    await user.click(screen.getByLabelText("画中画"));
    expect(enter).toHaveBeenCalledOnce();
    Object.defineProperty(document, "pictureInPictureElement", {
      value: video,
      configurable: true,
    });
    Object.defineProperty(document, "exitPictureInPicture", { value: exit, configurable: true });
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

it("逐字稿段头不附带分片入口", () => {
  render(
    <LiveWorkbench
      session={session}
      segments={[first]}
      timeline={null}
      playback={{
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 40000 }],
      }}
    />,
  );
  expect(screen.queryByRole("link", { name: /分片 #/ })).toBeNull();
  expect(screen.queryByText(/分片 #/)).toBeNull();
  expect(screen.getByRole("button", { name: "定位录像 00:00:01" })).toHaveAttribute(
    "title",
    "定位录像 · 00:00:01.100 – 00:00:31.250",
  );
});

it("任务定位打开逐字稿并标出对应分片", async () => {
  render(
    <LiveWorkbench
      session={session}
      segments={[first, last]}
      timeline={null}
      taskStart={first.start_ms}
      taskSequence={first.sequence_no}
      openPanel="逐字稿"
    />,
  );
  expect(await screen.findByRole("button", { name: "逐字稿" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByText("目标 A+B").closest("[aria-pressed]")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

it("任务分片按会话毫秒定位，真实缺口不跳到下一片", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [
      { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 10000 },
      { kind: "GAP", gap_cause: "DISCONNECT", segment_id: null, start_ms: 10000, end_ms: 14000 },
      { kind: "VIDEO", segment_id: "b", start_ms: 14000, end_ms: 30000 },
    ],
  };
  const view = render(
    <LiveWorkbench
      taskStart={15050}
      session={session}
      segments={[]}
      timeline={null}
      playback={playback}
    />,
  );
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("15050");
  view.unmount();
  render(
    <LiveWorkbench
      taskStart={12000}
      session={session}
      segments={[]}
      timeline={null}
      playback={playback}
    />,
  );
  expect(screen.getByText(/暂无可用录像，未定位/)).toBeVisible();
});

it("直播时间轴组词时保持位置，新增主题、返回页签与清空均尊重搜索定位", () => {
  const view = (version: string) => (
    <LiveWorkbench
      session={session}
      segments={[first]}
      timeline={{ ...timeline, version_id: version }}
    />
  );
  const { rerender } = render(view("v1"));
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  const input = screen.getByLabelText("搜索整场时间轴");
  const panel = screen.getByText("板块观察").closest<HTMLElement>(".app-scrollbar");
  if (!panel) throw Error("时间轴滚动区缺失");
  Object.defineProperties(panel, { clientHeight: { value: 120 }, scrollHeight: { value: 900 } });
  panel.scrollTop = 220;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (
    this: HTMLElement,
  ) {
    return new DOMRect(0, this.tagName === "MARK" ? 360 - panel.scrollTop : 0, 300, 24);
  });
  fireEvent.compositionStart(input);
  fireEvent.change(input, { target: { value: "观察" } });
  fireEvent.keyDown(input, { key: "Escape" });
  expect(input).toHaveValue("观察");
  rerender(view("v2"));
  expect(panel.scrollTop).toBe(220);
  fireEvent.compositionEnd(input);
  expect(panel.scrollTop).toBe(320);
  rerender(view("v3"));
  expect(panel.scrollTop).toBe(320);
  fireEvent.click(screen.getByRole("button", { name: "逐字稿" }));
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  expect(panel.scrollTop).toBe(320);
  fireEvent.keyDown(input, { key: "Escape" });
  expect(panel.scrollTop).toBe(320);
});

it("逐字稿组词时不移到候选词，确认后定位，拖动进度条不覆盖搜索定位", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 90000 }],
  };
  render(
    <LiveWorkbench
      session={session}
      segments={[first, last]}
      timeline={null}
      playback={playback}
    />,
  );
  const panel = screen.getByLabelText("逐字稿分片");
  const input = screen.getByLabelText("搜索整场逐字稿");
  Object.defineProperties(panel, { clientHeight: { value: 100 }, scrollHeight: { value: 900 } });
  panel.getBoundingClientRect = () => new DOMRect(0, 0, 300, 100);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (
    this: HTMLElement,
  ) {
    return new DOMRect(0, (this.tagName === "MARK" ? 360 : 0) - panel.scrollTop, 300, 24);
  });
  fireEvent.compositionStart(input);
  fireEvent.change(input, { target: { value: "回顾" } });
  expect(panel.scrollTop).toBe(0);
  fireEvent.compositionEnd(input);
  expect(panel.scrollTop).toBe(292);
  fireEvent.change(screen.getByRole("slider", { name: "会话回放位置" }), {
    target: { value: "1500" },
  });
  expect(panel.scrollTop).toBe(292);
  expect(within(panel).getByText(first.text)).toHaveAttribute("data-playing-transcript", "true");
});

it("时间轴延后变得可滚动时，旧页签阅读位置不覆盖本次搜索", () => {
  const tab = "/live/" + session.id;
  useLayoutStore.getState().setTabValue(tab, "live.reading.timelineScroll", "450");
  const view = (more: boolean) => (
    <TabIdentityContext.Provider value={tab}>
      <LiveWorkbench
        session={session}
        segments={[first]}
        timeline={
          more
            ? {
                ...timeline,
                entries: timeline.entries.concat(
                  timeline.entries.map((entry) => ({
                    ...entry,
                    entry_key: "new",
                    position: 1,
                    heading: "新增",
                  })),
                ),
              }
            : timeline
        }
      />
    </TabIdentityContext.Provider>
  );
  const { rerender } = render(view(false));
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  fireEvent.change(screen.getByLabelText("搜索整场时间轴"), { target: { value: "观察" } });
  const mark = screen.getByText("观察", { selector: "mark" });
  const panel = mark.closest<HTMLElement>(".app-scrollbar");
  if (!panel) throw Error("时间轴滚动区缺失");
  Object.defineProperties(panel, { clientHeight: { value: 120 }, scrollHeight: { value: 900 } });
  mark.getBoundingClientRect = () => new DOMRect(0, 360 - panel.scrollTop, 80, 24);
  panel.scrollTop = 320;
  rerender(view(true));
  expect(panel.scrollTop).toBe(320);
});

it("转写的相邻空响应显示一次，不混入正文或显示成故障", () => {
  const progress = {
    audio_bps: 10000,
    transcript_bps: 5000,
    correction_bps: null,
    timeline_bps: null,
    empty_asr_ranges: [{ start_ms: 25544, end_ms: 62998 }],
    summary_state: "NONE" as const,
    task_id: null,
    summary_message: "",
  };
  const view = (restored: boolean) => (
    <LiveWorkbench
      session={{ ...session, analysis_progress: progress }}
      playback={livePlayback("run")}
      segments={[
        { ...first, end_ms: 25544 },
        {
          ...first,
          id: "empty",
          start_ms: 25544,
          end_ms: 29995,
          sequence_no: 1,
          text: restored ? "新稿" : "",
        },
        { ...first, id: "empty2", start_ms: 29995, end_ms: 62998, sequence_no: 2, text: "" },
        { ...last, start_ms: 62998, sequence_no: 3 },
      ]}
      timeline={{
        ...timeline,
        missing_ranges: [
          { start_ms: 25544, end_ms: 29995, reason: "ASR_MISSING" },
          { start_ms: 29995, end_ms: 62998, reason: "ASR_MISSING" },
        ],
      }}
    />
  );
  const { rerender } = render(view(false));
  expect(screen.getByText("已识别，未返回文字")).toBeVisible();
  expect(screen.getByTitle("00:00:25.544 – 00:01:02.998")).toBeVisible();
  expect(screen.getAllByRole("article")).toHaveLength(2);
  expect(screen.queryByText("转写缺失")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /定位未返回文字的录像/ }));
  rerender(view(true));
  expect(screen.queryByText("已识别，未返回文字")).toBeNull();
  expect(screen.queryByText("转写缺失")).toBeNull();
  expect(screen.getByRole("button", { name: "新稿" })).toHaveAttribute(
    "data-playing-transcript",
    "true",
  );
  expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent("新稿");
});
