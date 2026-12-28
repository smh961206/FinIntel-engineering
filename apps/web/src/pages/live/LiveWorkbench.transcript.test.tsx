import { act, within, fireEvent, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useLayoutStore } from "../../stores/layoutStore";
import { TabIdentityContext } from "../../stores/tabState";
import { LiveWorkbench } from "./LiveWorkbench";
import { render, session, first, last, timeline, livePlayback } from "../../test/liveWorkbench";
import userEvent from "@testing-library/user-event";
import type { ApiSchemas } from "../../api/client";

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
  expect(screen.queryByRole("button", { name: "查看逐字稿" })).toBeNull();
  await user.keyboard("{ArrowLeft}");
  expect(text).toHaveFocus();
  expect(text).toHaveAttribute("aria-pressed", "true");
  expect(input).toHaveValue("不存在");
  await user.click(screen.getByRole("button", { name: "清空逐字稿搜索" }));
  expect(input).toHaveFocus();
  expect(input).toHaveValue("");
  expect(screen.getByText(first.text)).toBeVisible();
  expect(screen.queryByText("正在回看")).toBeNull();
});

it("播放进度双向联动，手动滚动后保持自由阅读，主动返回才恢复跟随", async () => {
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
    await act(() => vi.advanceTimersByTimeAsync(60000));
    expect(panel.scrollTop).toBe(5);
    expect(slider).toHaveValue("3500");
    expect(screen.getByRole("button", { name: /回到当前播放位置|回到最新内容/ })).toBeVisible();
    fireEvent.click(returnButton());
    expect(screen.queryByRole("status", { name: "阅读模式" })).toBeNull();
    expect(screen.queryByRole("button", { name: "回到当前播放位置" })).toBeNull();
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
  expect(document.querySelectorAll("[data-transcript-paragraph]")).toHaveLength(1);
  expect(screen.queryByText("说话人")).toBeNull();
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
  expect(document.querySelectorAll("[data-transcript-paragraph]")).toHaveLength(1);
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
  expect(document.querySelectorAll("[data-transcript-paragraph]")).toHaveLength(2);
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
  expect(screen.queryByRole("switch", { name: "显示无文字时段" })).toBeNull();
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
  expect(screen.queryByText("临时排版")).toBeNull();
  expect(full).toHaveAccessibleDescription("临时排版");
  const gold = screen.getByRole("button", { name: "另一个观点是黄金。" });
  const silver = screen.getByRole("button", { name: "再看白银。" });
  expect(screen.getAllByRole("article")).toHaveLength(3);
  expect(full).toHaveAttribute("data-source", String(first.start_ms));
  expect(gold).toHaveAttribute("data-source", "3000");
  expect(silver).toHaveAttribute("data-source", "3000");
  await user.click(silver);
  expect(screen.getByRole("slider", { name: "会话回放位置" })).toHaveValue("3000");
  expect(silver).toHaveAttribute("data-playing-transcript", "true");
  expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent(/^再看白银。$/);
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
  expect(document.querySelectorAll("[data-transcript-paragraph]")).toHaveLength(2);
  const transcript = within(screen.getByLabelText("逐字稿分片"));
  expect(transcript.queryByText(/原文边界|模型分段|本段排版来源/)).toBeNull();
  expect(
    transcript.getByRole("button", { name: "这个观点还没有说完。" }),
  ).toHaveAccessibleDescription("原文边界 · 模型分段");
  expect(transcript.getByRole("button", { name: "再看白银。" })).toHaveAccessibleDescription(
    "模型分段",
  );
  expect(transcript.getByRole("button", { name: "再看白银。" }).title).not.toContain("模型分段");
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
  expect(document.querySelectorAll("[data-transcript-paragraph]")).toHaveLength(1);
  for (const patch of [
    { part_no: 2 },
    { sequence_no: 3 },
    { start_ms: 37000 },
    { start_ms: 31000 },
    { end_ms: 120000 },
    { text: "长".repeat(241) },
  ]) {
    rerender(view({ ...next, ...patch }));
    expect(document.querySelectorAll("[data-transcript-paragraph]")).toHaveLength(2);
  }
  rerender(view(next, [{ start_ms: 31250, end_ms: 31350, reason: "ASR_MISSING" }]));
  expect(document.querySelectorAll("[data-transcript-paragraph]")).toHaveLength(2);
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

it.each([false, true])("录像索引加载后只定位一次，手动滚动取消定位=%s", (interrupted) => {
  const view = (loading: boolean) => (
    <LiveWorkbench
      session={session}
      segments={[first, last]}
      timeline={null}
      taskStart={first.start_ms}
      taskSequence={first.sequence_no}
      openPanel="逐字稿"
      loading={{ transcript: false, timeline: false, playback: loading }}
    />
  );
  const { rerender } = render(view(true));
  const row = screen.getByText(first.text).closest("article");
  if (!row) throw new Error("缺少目标分片");
  const reveal = vi.spyOn(row, "scrollIntoView");
  expect(row).not.toHaveAttribute("aria-current", "true");
  if (interrupted) fireEvent.wheel(screen.getByLabelText("逐字稿分片"));
  rerender(view(false));
  rerender(view(false));
  expect(reveal).toHaveBeenCalledTimes(interrupted ? 0 : 1);
});

it("任务的分片序号和时间必须同时匹配，不能选中其他分段的同序号或相邻文字", () => {
  const view = (time: number) => (
    <LiveWorkbench
      session={session}
      segments={[first, last]}
      timeline={null}
      taskSequence={first.sequence_no}
      taskStart={time}
      openPanel="逐字稿"
    />
  );
  const { unmount } = render(view(last.start_ms));
  expect(screen.getByText(/无法确认任务对应的文字/)).toBeVisible();
  for (const text of [first.text, last.text])
    expect(screen.getByText(text).closest("[aria-pressed]")).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  unmount();
  render(view(first.start_ms + 1));
  expect(screen.getByText(/无法确认任务对应的文字/)).toBeVisible();
});

it("同序号的前一部分不能拦截后页精确定位", () => {
  const target = { ...last, part_no: 2, sequence_no: first.sequence_no };
  const load = vi.fn();
  const view = (ready: boolean) => (
    <LiveWorkbench
      session={session}
      segments={ready ? [first, target] : [first]}
      timeline={null}
      taskStart={target.start_ms}
      taskSequence={target.sequence_no}
      openPanel="逐字稿"
      hasMore={!ready}
      pagination={{ cursor: ready ? null : "a", busy: false, failed: false, load, count: 1 }}
    />
  );
  const { rerender } = render(view(false));
  expect(load).toHaveBeenCalledTimes(1);
  expect(screen.getByText(first.text).closest("[aria-pressed]")).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  rerender(view(true));
  expect(screen.getByText(target.text).closest("[aria-pressed]")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

it("原分片在跨片合句中仍能定位，不依赖句首序号或句首时间", () => {
  const second = { ...last, sequence_no: 1, start_ms: first.end_ms };
  render(
    <LiveWorkbench
      session={session}
      segments={[{ ...first, audio_gap_after: false }, second]}
      timeline={null}
      taskSequence={second.sequence_no}
      openPanel="逐字稿"
    />,
  );
  expect(screen.getByText(first.text + second.text).closest("[aria-pressed]")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

it("单独的序号在不同部分重复时不猜测原句", () => {
  render(
    <LiveWorkbench
      session={session}
      segments={[first, { ...last, part_no: 2, sequence_no: first.sequence_no }]}
      timeline={null}
      taskSequence={first.sequence_no}
      openPanel="逐字稿"
    />,
  );
  expect(screen.getByText(/无法确认任务对应的文字/)).toBeVisible();
});

it("查找分片时只补载同一游标一次，等加载和重试结束才提示无法定位", () => {
  const load = vi.fn();
  const view = (cursor: string | null, busy = false, failed = false, loading = false) => (
    <LiveWorkbench
      session={session}
      segments={[first]}
      timeline={null}
      taskStart={last.start_ms}
      taskSequence={last.sequence_no}
      openPanel="逐字稿"
      loading={{ transcript: loading, timeline: false, playback: false }}
      hasMore={!!cursor}
      pagination={{ cursor, busy, failed, load, count: 1 }}
    />
  );
  const { rerender } = render(view(null, false, false, true));
  expect(screen.queryByText(/无法确认任务对应的文字/)).toBeNull();
  rerender(view("a"));
  rerender(view("a"));
  expect(load).toHaveBeenCalledTimes(1);
  rerender(view(null, true));
  expect(screen.queryByText(/无法确认任务对应的文字/)).toBeNull();
  rerender(view(null, false, true));
  expect(screen.queryByText(/无法确认任务对应的文字/)).toBeNull();
  rerender(view(null));
  expect(screen.getByText(/无法确认任务对应的文字/)).toBeVisible();
});

it("用户已开始阅读，迟到的分片不再抢回位置", () => {
  const load = vi.fn();
  const view = (ready: boolean) => (
    <LiveWorkbench
      session={session}
      segments={ready ? [first, last] : [first]}
      timeline={null}
      taskStart={last.start_ms}
      taskSequence={last.sequence_no}
      openPanel="逐字稿"
      hasMore={!ready}
      pagination={{ cursor: ready ? null : "a", busy: false, failed: false, load, count: 1 }}
    />
  );
  const { rerender } = render(view(false));
  expect(load).toHaveBeenCalledTimes(1);
  fireEvent.wheel(screen.getByText(first.text), { deltaY: 120 });
  rerender(view(true));
  expect(screen.getByText(last.text).closest("[aria-pressed]")).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  expect(screen.queryByText(/无法确认任务对应的文字/)).toBeNull();
});

it("长场定位有补载上限，暂停后仍可手动加载", () => {
  const load = vi.fn();
  const view = (count: number, hasMore = true) => (
    <LiveWorkbench
      session={session}
      segments={[first]}
      timeline={null}
      taskStart={last.start_ms}
      taskSequence={last.sequence_no}
      openPanel="逐字稿"
      hasMore={hasMore}
      pagination={{
        cursor: hasMore ? String(count) : null,
        busy: false,
        failed: false,
        load,
        count,
      }}
    />
  );
  const { rerender } = render(view(1));
  for (let count = 2; count <= 12; count++) rerender(view(count));
  expect(load).toHaveBeenCalledTimes(10);
  expect(screen.getByText(/已暂停自动加载/)).toBeVisible();
  expect(screen.queryByText(/无法确认任务对应的文字/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "加载更多逐字稿" }));
  expect(load).toHaveBeenCalledTimes(11);
  rerender(view(13, false));
  expect(screen.getByText(/无法确认任务对应的文字/)).toBeVisible();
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

const emptyProgress = {
  audio_bps: 10000,
  transcript_bps: 5000,
  correction_bps: null,
  timeline_bps: null,
  empty_asr_ranges: [{ start_ms: 25544, end_ms: 62998 }],
  summary_state: "NONE" as const,
  task_id: null,
  summary_message: "",
};

it("相邻空识别始终隐藏，补稿后以正文为准", async () => {
  const user = userEvent.setup();
  const view = (restored: boolean) => (
    <LiveWorkbench
      session={{ ...session, analysis_progress: emptyProgress }}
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
  expect(screen.queryByRole("switch", { name: "显示无文字时段" })).toBeNull();
  expect(screen.queryByText("已识别，未返回文字")).toBeNull();
  expect(screen.queryByRole("button", { name: /定位未返回文字的录像/ })).toBeNull();
  expect(screen.getAllByRole("article")).toHaveLength(2);
  expect(screen.queryByText("转写缺失")).toBeNull();
  await user.click(screen.getByRole("button", { name: "复制整场逐字稿" }));
  expect(await navigator.clipboard.readText()).toBe(first.text + "\n\n" + last.text);
  const selection = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(screen.getByLabelText("逐字稿分片"));
  selection?.removeAllRanges();
  selection?.addRange(range);
  fireEvent(document, new Event("selectionchange"));
  await user.click(screen.getByLabelText("复制选文"));
  expect(await navigator.clipboard.readText()).toBe(first.text + "\n" + last.text);
  selection?.removeAllRanges();
  await user.type(screen.getByRole("searchbox"), "未返回文字");
  expect(screen.getByText("没有找到匹配的内容")).toBeVisible();
  await user.keyboard("{Escape}");
  rerender(view(true));
  fireEvent.click(screen.getByRole("button", { name: "新稿" }));
  expect(screen.queryByText("已识别，未返回文字")).toBeNull();
  expect(screen.queryByText("转写缺失")).toBeNull();
  expect(screen.getByRole("button", { name: "新稿" })).toHaveAttribute(
    "data-playing-transcript",
    "true",
  );
  expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent("新稿");
});

it("全空旧场次和切场后均无空识别开关或定位入口", () => {
  const view = (id: string, hasMore = false) => (
    <LiveWorkbench
      session={{
        ...session,
        id,
        ended_at: session.detected_at,
        session_state: "CLOSED",
        platform_state: "OFFLINE",
        analysis_progress: { ...emptyProgress, transcript_bps: 0, summary_state: "UNAVAILABLE" },
      }}
      segments={[]}
      timeline={null}
      hasMore={hasMore}
      playback={{
        session_id: id,
        items: [{ kind: "VIDEO", segment_id: "video", start_ms: 0, end_ms: 70000 }],
      }}
    />
  );
  const { rerender } = render(view("old", true));
  const name = "显示无文字时段";
  expect(screen.queryByRole("switch", { name })).toBeNull();
  rerender(view("old"));
  const layout = screen.getByRole("separator", { name: "调整逐字稿与播放器宽度" }).parentElement;
  Object.defineProperty(layout, "clientWidth", { configurable: true, value: 320 });
  fireEvent(window, new Event("resize"));
  expect(screen.queryByRole("switch", { name })).toBeNull();
  expect(screen.getByText("未形成可用逐字稿")).toBeVisible();
  expect(screen.queryByRole("searchbox")).toBeNull();
  expect(screen.queryByRole("button", { name: /复制整场逐字稿/ })).toBeNull();
  expect(screen.queryByRole("button", { name: /定位未返回文字的录像/ })).toBeNull();
  rerender(view("other"));
  expect(screen.queryByRole("switch", { name })).toBeNull();
  expect(screen.queryByText("已识别，未返回文字")).toBeNull();
});

it("隐藏空识别后真实转写缺失和播放器断流标记始终可见", () => {
  const empty = { start_ms: first.end_ms, end_ms: 40000 };
  render(
    <LiveWorkbench
      session={{ ...session, analysis_progress: { ...emptyProgress, empty_asr_ranges: [empty] } }}
      segments={[first, last]}
      timeline={{
        ...timeline,
        missing_ranges: [
          { ...empty, reason: "转写缺失" },
          { start_ms: 40000, end_ms: last.start_ms, reason: "ASR_MISSING" },
        ],
      }}
      playback={{
        session_id: session.id,
        items: [
          { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: first.end_ms },
          {
            kind: "GAP",
            segment_id: null,
            start_ms: first.end_ms,
            end_ms: last.start_ms,
            gap_cause: "DISCONNECT",
          },
          { kind: "VIDEO", segment_id: "b", start_ms: last.start_ms, end_ms: last.end_ms },
        ],
      }}
    />,
  );
  const panel = within(screen.getByLabelText("逐字稿分片"));
  expect(panel.getByText("转写缺失")).toBeVisible();
  expect(screen.getByRole("button", { name: /断流 ·/ })).toBeVisible();
  expect(panel.queryByText("已识别，未返回文字")).toBeNull();
  expect(panel.queryByRole("button", { name: /定位未返回文字的录像/ })).toBeNull();
});

it.each(["滚轮", "触屏", "空格", "翻页", "清空搜索"])(
  "%s 后持续自由阅读，跨句只更新高亮，不改变暂停意图",
  async (method) => {
    vi.useFakeTimers();
    try {
      render(
        <LiveWorkbench
          session={session}
          segments={[first, last]}
          timeline={timeline}
          playback={{
            session_id: session.id,
            items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 90000 }],
          }}
        />,
      );
      const panel = screen.getByLabelText("逐字稿分片");
      Object.defineProperties(panel, {
        clientHeight: { value: 120 },
        scrollHeight: { value: 900 },
      });
      panel.getBoundingClientRect = () => new DOMRect(0, 0, 320, 120);
      const next = screen.getByRole("button", { name: last.text });
      next.getBoundingClientRect = () => new DOMRect(0, 500 - panel.scrollTop, 320, 25);
      const slider = screen.getByRole("slider", { name: "会话回放位置" });
      fireEvent.change(slider, { target: { value: "1300" } });
      if (method === "滚轮") fireEvent.wheel(panel, { deltaY: 50 });
      else if (method === "触屏") fireEvent.touchMove(panel);
      else if (method === "清空搜索") {
        fireEvent.change(screen.getByLabelText("搜索整场逐字稿"), { target: { value: "目标" } });
        fireEvent.click(screen.getByRole("button", { name: "清空逐字稿搜索" }));
      } else fireEvent.keyDown(panel, { key: method === "空格" ? " " : "PageDown" });
      const top = panel.scrollTop;
      expect(screen.getByRole("button", { name: /回到当前播放位置|回到最新内容/ })).toBeVisible();
      expect(screen.getByRole("button", { name: "播放" })).toBeEnabled();
      fireEvent.change(slider, { target: { value: "62000" } });
      await act(() => vi.advanceTimersByTimeAsync(12000));
      expect(next).toHaveAttribute("data-playing-transcript", "true");
      expect(panel.scrollTop).toBe(top);
      fireEvent.click(screen.getByRole("button", { name: "回到当前播放位置" }));
      expect(panel.scrollTop).toBeGreaterThan(top);
      expect(screen.queryByRole("status", { name: "阅读模式" })).toBeNull();
      expect(slider).toHaveValue("62000");
      expect(screen.getByRole("button", { name: "播放" })).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
  },
);

it("时间轴和逐字稿独立保持自由阅读，主动回到最新内容不改变另一页签", () => {
  render(<LiveWorkbench session={session} segments={[first, last]} timeline={timeline} />);
  const panel = screen.getByLabelText("逐字稿分片");
  fireEvent.touchMove(panel);
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  const topic = screen.getByText("板块观察").closest(".app-scrollbar");
  if (!topic) throw new Error("未找到时间轴");
  expect(screen.queryByRole("button", { name: "回到最新内容" })).toBeNull();
  fireEvent.keyDown(topic, { key: "PageDown" });
  expect(screen.getByRole("button", { name: /回到当前播放位置|回到最新内容/ })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "回到最新内容" }));
  expect(screen.queryByRole("button", { name: "回到最新内容" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "逐字稿" }));
  expect(screen.getByRole("button", { name: /回到当前播放位置|回到最新内容/ })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "回到最新内容" }));
  expect(screen.queryByRole("button", { name: "回到最新内容" })).toBeNull();
});
