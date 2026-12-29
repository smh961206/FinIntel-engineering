import { within, fireEvent, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { TabIdentityContext } from "../../stores/tabState";
import { LiveWorkbench } from "./LiveWorkbench";
import { render, session, first, last, timeline } from "../../test/liveWorkbench";
import userEvent from "@testing-library/user-event";
import type { ApiSchemas } from "../../api/client";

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
  expect(separator).toHaveAttribute("aria-valuenow", "58");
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
    value: () => ({ width: 600, left: 0, right: 600, top: 0, bottom: 500, height: 500 }),
  });

  fireEvent.keyDown(separator, { key: "ArrowRight" });
  expect(separator).toHaveAttribute("aria-valuenow", "60");
  expect(window.localStorage.getItem("finintel.live.split")).toBe("60");

  fireEvent.pointerDown(separator, { button: 0, pointerId: 1, clientX: 500 });
  fireEvent.pointerMove(separator, { pointerId: 1, clientX: 510 });
  fireEvent.pointerUp(separator, { pointerId: 1, clientX: 520 });
  expect(separator).toHaveAttribute("aria-valuenow", "62");
  expect(window.localStorage.getItem("finintel.live.split")).toBe("62");

  fireEvent.pointerDown(separator, { button: 0, pointerId: 2, clientX: 500 });
  fireEvent.pointerMove(separator, { pointerId: 2, clientX: 410 });
  fireEvent.pointerCancel(separator, { pointerId: 2, clientX: 0 });
  expect(window.localStorage.getItem("finintel.live.split")).toBe("62");
  view.unmount();
  render(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  separator = screen.getByRole("separator", { name: "调整逐字稿与播放器宽度" });
  expect(separator).toHaveAttribute("aria-valuenow", "62");
  fireEvent.keyDown(separator, { key: "Home" });
  expect(separator).toHaveAttribute("aria-valuenow", "58");
});

function resizeWorkbench(width: number) {
  const layout = screen.getByRole("separator", { name: "调整逐字稿与播放器宽度" }).parentElement;
  if (!layout) throw Error("没有分栏容器");
  Object.defineProperty(layout, "clientWidth", { configurable: true, value: width });
  fireEvent(window, new Event("resize"));
}

it("旧宽度保留，缩窄只限制实际显示，Home 与双击在还原宽屏后恢复 58%", () => {
  localStorage.setItem("finintel.live.split", "42");
  render(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  expect(screen.queryByRole("region", { name: "AI 问答" })).toBeNull();
  const separator = screen.getByRole("separator", { name: "调整逐字稿与播放器宽度" });
  expect(separator).toHaveAttribute("aria-valuenow", "42");
  resizeWorkbench(1200);
  fireEvent.keyDown(separator, { key: "ArrowRight", shiftKey: true });
  expect(separator).toHaveAttribute("aria-valuenow", "46");
  fireEvent.doubleClick(separator);
  expect(separator).toHaveAttribute("aria-valuenow", "58");
  fireEvent.keyDown(separator, { key: "ArrowRight", shiftKey: true });
  resizeWorkbench(800);
  expect(separator).toHaveAttribute("aria-valuemin", "36");
  expect(separator).toHaveAttribute("aria-valuemax", "55");
  expect(separator).toHaveAttribute("aria-valuenow", "55");
  resizeWorkbench(390);
  resizeWorkbench(1200);
  expect(separator).toHaveAttribute("aria-valuenow", "62");
  expect(localStorage.getItem("finintel.live.split")).toBe("62");
  resizeWorkbench(800);
  fireEvent.keyDown(separator, { key: "Home" });
  expect(separator).toHaveAttribute("aria-valuenow", "55");
  resizeWorkbench(1200);
  expect(separator).toHaveAttribute("aria-valuenow", "58");
  expect(localStorage.getItem("finintel.live.split")).toBe("58");
});

it("窄屏收起画面复用当前播放器、保留进度与控制，点击分片恢复画面", () => {
  render(
    <LiveWorkbench
      session={session}
      segments={[first]}
      timeline={null}
      playback={{
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: "video", start_ms: 0, end_ms: 40000 }],
      }}
    />,
  );
  resizeWorkbench(390);
  const frame = screen.getByLabelText("录像播放器");
  const slider = screen.getByRole("slider", { name: "会话回放位置" });
  fireEvent.click(screen.getByRole("button", { name: "收起画面" }));
  expect(screen.getByLabelText("录像播放器")).toBe(frame);
  expect(frame).toHaveAttribute("aria-hidden", "true");
  expect(screen.getByRole("button", { name: "展开画面" })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toBe(slider);
  expect(screen.getByRole("button", { name: "播放" })).toBeEnabled();
  expect(screen.getByRole("slider", { name: "音量" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "播放视频" })).toBeNull();
  resizeWorkbench(1200);
  expect(screen.queryByRole("button", { name: "展开画面" })).toBeNull();
  expect(screen.getByLabelText("录像播放器")).toBe(frame);
  expect(frame).toHaveAttribute("aria-hidden", "false");
  resizeWorkbench(390);
  fireEvent.click(screen.getByRole("button", { name: "展开画面" }));
  expect(screen.getByLabelText("录像播放器")).toBe(frame);
  fireEvent.click(screen.getByRole("button", { name: "收起画面" }));
  fireEvent.click(screen.getByRole("button", { name: first.text }));
  expect(screen.getByRole("button", { name: "收起画面" })).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("1100");
  expect(screen.getByRole("button", { name: "播放" })).toBeEnabled();
});
it("向上回看暂停跟随，重复事件和修订不重复计数，滚到底仍由用户主动恢复", () => {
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
  rerender(view([first, last, { ...last, id: "new" }]));
  expect(panel.scrollTop).toBe(500);
  expect(screen.getByRole("button", { name: /回到当前播放位置|回到最新内容/ })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "回到最新内容" }));
  expect(screen.queryByText(/段新内容/)).toBeNull();
  expect(screen.queryByRole("button", { name: "回到最新内容" })).toBeNull();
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
  expect(screen.getByText("没有可用逐字稿，请查看转写进度。")).toBeVisible();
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
  fireEvent.click(screen.getByRole("button", { name: "总结" }));
  expect(screen.queryByRole("article", { name: "下播速报" })).toBeNull();
  expect(
    within(screen.getByRole("region", { name: "整场总结" })).queryByText("银行板块率先走强。"),
  ).toBeNull();
  expect(screen.getByRole("heading", { name: "正在生成分章和整场总结…" })).toBeVisible();
  expect(screen.queryByText("下播整场总结")).toBeNull();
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
  expect(screen.getByRole("button", { name: "总结" })).toHaveAttribute(
    "aria-description",
    "处理中",
  );
  expect(screen.queryByText("正在更新，可继续阅读现有内容")).toBeNull();
  expect(screen.queryByRole("link", { name: "查看任务" })).toBeNull();
  expect(screen.getByRole("searchbox", { name: "搜索整场总结" })).toBeVisible();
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

it("总结发布版本不可用时不据此将空的时间轴与逐字稿判为无输入", async () => {
  const user = userEvent.setup();
  render(
    <LiveWorkbench
      session={{
        ...session,
        session_state: "CLOSED",
        platform_state: "OFFLINE",
        ended_at: session.detected_at,
        analysis_progress: {
          audio_bps: 9800,
          transcript_bps: 9500,
          correction_bps: 9500,
          timeline_bps: 9400,
          summary_state: "UNAVAILABLE",
          summary_message: "本轮总结发布版本不可用，请核对任务结果和报告引用。",
          task_id: "summary",
        },
      }}
      segments={[]}
      timeline={null}
    />,
  );
  await user.click(screen.getByRole("button", { name: "总结" }));
  expect(screen.getByRole("heading", { name: "本轮总结发布版本不可用" })).toBeVisible();
  expect(screen.getByText("请核对任务结果和报告引用。")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "逐字稿" }));
  expect(screen.getByText("暂无逐字稿")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "时间轴" }));
  expect(screen.getByText("时间轴尚未生成")).toBeVisible();
});
