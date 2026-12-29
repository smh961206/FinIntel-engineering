import userEvent from "@testing-library/user-event";
import { useLayoutStore } from "../../stores/layoutStore";
import { TabIdentityContext } from "../../stores/tabState";
import { fireEvent, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { first, last, render, session, timeline } from "../../test/liveWorkbench";
import { LiveWorkbench } from "./LiveWorkbench";

type Segment = ApiSchemas["TranscriptSegment"];
const revised: Segment = {
  ...first,
  raw_text: "原名。甲说甲。",
  text: "正式名称。甲说甲。",
  corrected_version_id: "v1",
  correction_evidence: {
    source: "model",
    edits: [
      {
        start: 0,
        end: 2,
        original: "原名",
        replacement: "正式名称",
        kind: "term",
        attention: false,
        reason: "名称校对",
      },
    ],
    uncertain_terms: [{ text: "甲", reason: "原词不明确", attention: true, candidates: ["乙"] }],
  },
};
const body = () => screen.getByLabelText("逐字稿分片");
const row = (text: string) => within(body()).getByRole("button", { name: text });
const keyword = (value: string) =>
  fireEvent.change(screen.getByRole("searchbox"), { target: { value } });

it.each(["raw", "compare"])("忽略旧标签保存的 %s，搜索复制只含校对正文", async (edition) => {
  const user = userEvent.setup();
  const tab = "/live/" + session.id;
  useLayoutStore.getState().setTabValue(tab, "live.reading.edition", JSON.stringify(edition));
  render(
    <TabIdentityContext value={tab}>
      <LiveWorkbench session={session} segments={[revised, last]} timeline={null} />
    </TabIdentityContext>,
  );
  expect(row("正式名称。")).toBeVisible();
  expect(screen.queryByRole("group", { name: "逐字稿版本" })).toBeNull();
  expect(screen.queryByRole("group", { name: "修改依据" })).toBeNull();
  expect(body()).not.toHaveTextContent(/原名|乙|名称校对/);
  for (const term of ["原名", "乙", "名称校对"]) {
    keyword(term);
    expect(screen.getByText("没有找到匹配的内容")).toBeVisible();
  }
  keyword("");
  await user.click(screen.getByRole("button", { name: "复制整场逐字稿" }));
  const text = await navigator.clipboard.readText();
  expect(text).toContain("正式名称");
  expect(text).not.toMatch(/原名|乙|名称校对/);
});

it("仅原稿、混合和迟到校对均不泄露未校对的文字，也不误报整场可复制", async () => {
  const user = userEvent.setup();
  const pending = { ...last, corrected_version_id: null, text: "未经校对的片段" };
  const page = (segments: Segment[]) => (
    <LiveWorkbench session={session} segments={segments} timeline={null} />
  );
  const view = render(page([pending]));
  expect(screen.getByRole("heading", { name: "已转写，尚未校对" })).toBeVisible();
  expect(screen.queryByRole("link", { name: "查看任务" })).toBeNull();
  expect(screen.getByRole("button", { name: "逐字稿" })).toHaveAttribute(
    "aria-description",
    "待校对",
  );
  expect(screen.queryByRole("searchbox")).toBeNull();
  expect(body()).not.toHaveTextContent(pending.text);
  view.rerender(page([{ ...revised, raw_text: null }, pending]));
  expect(screen.queryByText("仅显示已校对的内容。")).toBeNull();
  expect(screen.getByRole("button", { name: "逐字稿" })).toHaveAttribute(
    "title",
    "仅显示已校对的内容",
  );
  expect(screen.queryByText("仍有文字未经校对")).toBeNull();
  expect(screen.queryByRole("link", { name: "查看任务" })).toBeNull();
  expect(screen.queryByRole("button", { name: "复制整场逐字稿" })).toBeNull();
  const copy = screen.getByRole("button", { name: "复制已加载的校对稿" });
  expect(copy).toHaveAttribute("title", "复制已加载的校对稿");
  expect(copy).toHaveTextContent(/^$/);
  await user.click(copy);
  expect(within(copy).getByRole("status")).toHaveTextContent("已复制已加载的校对稿");
  expect(within(copy).getByRole("status")).toHaveClass("sr-only");
  expect(await navigator.clipboard.readText()).not.toContain(pending.text);
  keyword("未经校对");
  expect(screen.getByText("校对稿搜索完成，仅含已加载内容")).toBeVisible();
  expect(screen.getByText("没有找到匹配的内容")).toBeVisible();
  keyword("");
  view.rerender(page([revised, pending, last]));
  expect(row(last.text)).toBeVisible();
  expect(screen.queryByText("仅显示已校对的内容。")).toBeNull();
  expect(screen.getByRole("button", { name: "复制整场逐字稿" })).toBeEnabled();
});

it("播放时仅按校对字位高亮，切换页签不改变字幕版本和位置", () => {
  const playback: ApiSchemas["LivePlayback"] = {
    session_id: session.id,
    items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 35000 }],
  };
  const line = {
    ...revised,
    word_times: [
      { offset: 0, until: 1, start_ms: 1200, end_ms: 1550 },
      { offset: 5, until: 6, start_ms: 5000, end_ms: 5300 },
    ],
    raw_word_times: [
      { offset: 0, until: 1, start_ms: 1200, end_ms: 1660 },
      { offset: 3, until: 4, start_ms: 8100, end_ms: 8500 },
    ],
  };
  render(<LiveWorkbench session={session} segments={[line]} timeline={null} playback={playback} />);
  const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
  fireEvent.playing(video);
  fireEvent.timeUpdate(video, { target: { currentTime: 6 } });
  const subtitle = screen.getByRole("note", { name: "视频字幕" });
  expect(subtitle).toHaveTextContent("甲说甲。");
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  fireEvent.click(screen.getByRole("button", { name: "逐字稿" }));
  expect(subtitle).toHaveTextContent("甲说甲。");
  expect(row("甲说甲。")).toHaveAttribute("data-playing-transcript", "true");
  expect(screen.getByLabelText("录像播放器")).toBe(video);
  expect(video.currentTime).toBe(6);
});

const joined: Segment = {
  ...first,
  text: "📈甲",
  raw_text: "📈甲。",
  corrected_version_id: "v1",
  audio_gap_after: false,
  correction_evidence: {
    source: "model",
    edits: [
      {
        start: 2,
        end: 3,
        original: "。",
        replacement: "",
        kind: "punctuation",
        attention: false,
        reason: "连续发言",
      },
    ],
    uncertain_terms: [],
  },
};
const nextPart = { ...last, sequence_no: 1, start_ms: first.end_ms, text: "甲乙。" };
const linkedTimeline = {
  ...timeline,
  missing_ranges: [],
  entries: timeline.entries.map((e) => ({
    ...e,
    anchor_ids: [nextPart.anchor_id, first.anchor_id],
  })),
};

it("分片定位保留合句中的次片，版本变化清除选择", () => {
  const page = (part: Segment) => (
    <LiveWorkbench
      session={session}
      segments={[joined, part]}
      timeline={linkedTimeline}
      openPanel="逐字稿"
      taskSequence={part.sequence_no}
    />
  );
  const view = render(page(nextPart));
  expect(row("📈甲甲乙。")).toHaveAttribute("aria-pressed", "true");
  view.rerender(page({ ...nextPart, raw_version_id: "other" }));
  expect(row("📈甲甲乙。")).toHaveAttribute("aria-pressed", "false");
});

it.each(["同片", "跨片"])("%s 合句搜索逐处命中校对正文", (kind) => {
  const segments =
    kind === "跨片"
      ? [joined, nextPart]
      : [{ ...joined, text: "📈甲甲乙。", raw_text: "📈甲。甲乙。" }];
  render(<LiveWorkbench session={session} segments={segments} timeline={null} />);
  keyword("甲");
  fireEvent.click(screen.getByRole("button", { name: "下一处匹配" }));
  expect(screen.getByText("2 / 2")).toBeVisible();
  const hit = body().querySelector("[data-active-search-hit=true]");
  expect(hit?.closest("[data-source]")?.textContent).toBe("📈甲甲乙。");
});
