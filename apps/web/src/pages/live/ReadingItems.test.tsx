import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { TimelineRow } from "./ReadingItems";

it("时间轴列表显示短主题名，复制仍保留已保存的完整标题", async () => {
  const user = userEvent.setup();
  const heading =
    "开篇闲谈：建议留后路，心理压力更小；市场大幅调整、情绪冰点；博主复盘追高者被反复套";
  const summary = "博主在正式内容前的一句闲谈，并复盘当日市场调整。";
  const topic: ApiSchemas["TimelineEntry"] = {
    entry_key: "topic",
    position: 0,
    heading,
    summary,
    state: "CLOSED",
    part_no: 1,
    start_ms: 12_000,
    end_ms: 30_000,
    anchor_ids: ["a"],
  };
  render(<TimelineRow topic={topic} playing={false} onSeek={vi.fn()} />);
  expect(screen.getByText("开篇闲谈")).toBeVisible();
  expect(screen.queryByText(/建议留后路/)).toBeNull();
  expect(screen.getByText(summary)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "复制主题和摘要" }));
  expect(await navigator.clipboard.readText()).toBe(heading + "\n" + summary);
});
