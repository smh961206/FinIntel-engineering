import { fireEvent, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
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
const choose = (name: string) =>
  fireEvent.click(
    within(screen.getByRole("group", { name: "逐字稿版本" })).getByRole("button", { name }),
  );
const body = () => screen.getByLabelText("逐字稿分片");
const row = (text: string) => within(body()).getByRole("button", { name: text });
const keyword = (value: string) =>
  fireEvent.change(screen.getByRole("searchbox"), { target: { value } });

it("阅读版本独立保留同一句、同一处搜索命中，对照文字及候选词不计入正文", () => {
  render(<LiveWorkbench session={session} segments={[revised, last]} timeline={null} />);
  expect(row("正式名称。")).toBeVisible();
  fireEvent.click(row("甲说甲。"));
  choose("原稿");
  expect(row("原名。")).toBeVisible();
  expect(row("甲说甲。").closest("article")).toHaveAttribute("aria-current", "true");
  expect(screen.getByRole("button", { name: "复制整场原稿" })).toBeEnabled();
  keyword("甲");
  fireEvent.click(screen.getByRole("button", { name: "下一处匹配" }));
  expect(screen.getByText("2 / 2")).toBeVisible();
  for (const name of ["校对稿", "修改对照", "校对稿", "原稿", "修改对照"]) {
    choose(name);
    expect(screen.getByText("2 / 2")).toBeVisible();
    expect(body().querySelectorAll("[data-active-search-hit=true]")).toHaveLength(1);
  }
  expect(screen.getByRole("group", { name: "修改依据" })).toHaveTextContent("重点核对");
  keyword("乙");
  expect(screen.getByText("没有找到匹配的内容")).toBeVisible();
});

it("旧响应缺原稿时保留缺失位置，复制与搜索不误报整场可用", () => {
  const missing = { ...revised, raw_text: null };
  const view = render(
    <LiveWorkbench session={session} segments={[missing, last]} timeline={null} />,
  );
  choose("原稿");
  expect(body()).toHaveTextContent("原稿暂不可用");
  expect(body()).not.toHaveTextContent("正式名称");
  expect(screen.getByRole("button", { name: "复制可用原稿" })).toBeVisible();
  keyword("正式名称");
  expect(screen.getByText("可用原稿中未找到匹配内容")).toBeVisible();
  view.rerender(<LiveWorkbench session={session} segments={[missing]} timeline={null} />);
  expect(screen.queryByRole("button", { name: /复制.*原稿/ })).toBeNull();
  choose("修改对照");
  expect(screen.getByRole("group", { name: "修改依据" })).toHaveTextContent("原稿暂不可用");
});

it("时间轴主引用已加载但没有原稿时不再请求后页，切回校对稿可查句", () => {
  const load = vi.fn();
  render(
    <LiveWorkbench
      session={session}
      segments={[{ ...revised, raw_text: null }]}
      timeline={timeline}
      hasMore
      pagination={{ busy: false, failed: false, count: 1, cursor: "next", load }}
    />,
  );
  choose("原稿");
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  fireEvent.click(screen.getByRole("button", { name: "查看关联逐字稿" }));
  expect(screen.getByText("关联原稿暂不可用，可切换校对稿")).toBeVisible();
  expect(load).not.toHaveBeenCalled();
  choose("校对稿");
  expect(row("正式名称。")).toBeVisible();
  expect(screen.getByRole("button", { name: "返回原主题" })).toBeEnabled();
});

it("播放时版本切换不替换视频、不套用校对字位、不改变字幕版本和位置", () => {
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
  choose("原稿");
  expect(row("原名。")).toHaveAttribute("data-playing-transcript", "true");
  expect(subtitle).toHaveTextContent("甲说甲。");
  choose("修改对照");
  expect(row("甲说甲。")).toHaveAttribute("data-playing-transcript", "true");
  expect(screen.getByLabelText("录像播放器")).toBe(video);
  expect(video.currentTime).toBe(6);
});
