import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { LiveWorkbench } from "./LiveWorkbench";

const session: ApiSchemas["LiveSession"] = {
  id: "session",
  creator_id: "creator",
  content_id: "content",
  platform: "bilibili",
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
it("分片按时间排序，搜索字面量并点击主题返回文字锚点，缺口及媒体限制明确展示", async () => {
  const user = userEvent.setup();
  render(<LiveWorkbench session={session} segments={[last, first]} timeline={timeline} />);
  expect(screen.getAllByRole("article")[0]).toHaveTextContent("目标");
  expect(screen.getByText("转写缺失")).toBeVisible();
  expect(screen.getByText(/仅支持文字定位/)).toBeVisible();
  const input = screen.getByRole("searchbox");
  await user.type(input, "a+b");
  expect(screen.getByText("A+B").tagName).toBe("MARK");
  expect(screen.queryByText("回顾")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /板块观察/ }));
  expect(input).toHaveValue("");
  expect(screen.getAllByRole("article")[0]).toHaveAttribute("aria-current", "true");
});
it("向上回看暂停跟随，重复事件和修订不重复计数，返回后跟随末尾", async () => {
  const user = userEvent.setup();
  const view = (segments: ApiSchemas["TranscriptSegment"][]) => (
    <LiveWorkbench session={session} segments={segments} timeline={timeline} />
  );
  const { rerender } = render(view([first]));
  const panel = screen.getByLabelText("逐字稿分片");
  Object.defineProperties(panel, { scrollHeight: { value: 600 }, clientHeight: { value: 100 } });
  fireEvent.scroll(panel, { target: { scrollTop: 90 } });
  rerender(view([first, { ...first, text: "已修订" }, last, last]));
  expect(screen.getByText("回看中 · 新增 1 段")).toBeVisible();
  expect(screen.getByText("已修订")).toBeVisible();
  expect(screen.getAllByRole("article")).toHaveLength(2);
  expect(panel.scrollTop).toBe(90);
  await user.click(screen.getByRole("button", { name: "返回实时位置" }));
  expect(panel.scrollTop).toBe(600);
});
it("缺少锚点不按猜测时间定位，其他内容的时间轴不得串入", async () => {
  const user = userEvent.setup();
  const { rerender } = render(
    <LiveWorkbench session={session} segments={[last]} timeline={timeline} hasMore />,
  );
  await user.click(screen.getByRole("button", { name: /板块观察/ }));
  expect(screen.getByText(/没有对应的文字锚点/)).toBeVisible();
  expect(screen.getByRole("article")).toHaveAttribute("aria-current", "false");
  rerender(
    <LiveWorkbench
      session={session}
      segments={[]}
      timeline={{ ...timeline, content_id: "another" }}
    />,
  );
  expect(screen.queryByText("板块观察")).not.toBeInTheDocument();
  expect(screen.getByText("缺口信息不可用")).toBeVisible();
  expect(screen.getByText("尚无可显示的逐字稿")).toBeVisible();
});

it("窄屏切换到时间轴，选择主题后回到逐字稿", async () => {
  const user = userEvent.setup();
  render(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  await user.click(screen.getByRole("button", { name: "时间轴" }));
  expect(screen.getByRole("button", { name: "时间轴" })).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByRole("button", { name: /板块观察/ }));
  expect(screen.getByRole("button", { name: "逐字稿" })).toHaveAttribute("aria-pressed", "true");
});
