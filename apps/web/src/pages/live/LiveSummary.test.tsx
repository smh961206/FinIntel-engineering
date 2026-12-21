import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import type { ApiSchemas } from "../../api/client";
import { LiveSummary } from "./LiveSummary";

const report: ApiSchemas["LiveTranscriptSummary"] = {
  session_id: "session",
  content_id: "content",
  version: "a".repeat(64),
  title: "整场回顾",
  brief: { heading: "核心摘要", text: "第一点\n第二点", anchor_ids: [] },
  sections: ["开场", "近况", "问答", "收尾"].map((heading) => ({
    heading,
    text: heading + "的内容。补充说明。",
    anchor_ids: [],
  })),
  citations: [],
  simulated: false,
  partial: false,
  gaps: [],
  limitations: [],
  transcribed_bps: 10000,
};

it("图文概览保留分段，复制完整章节且不重复概览", async () => {
  const user = userEvent.setup();
  render(<LiveSummary summary={report} />);
  expect(screen.queryByText("图文总结")).toBeNull();
  expect(screen.queryByText("已完成")).toBeNull();
  expect(screen.getByText("第二点")).toBeVisible();
  const table = screen.getByRole("table", { name: "其他话题" });
  expect(within(table).getByText("收尾的内容。")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const text = await navigator.clipboard.readText();
  expect(text).toContain("四、收尾\n收尾的内容。补充说明。");
  expect(text.match(/补充说明/g)).toHaveLength(4);
});

it("短总结隐藏空概览，剪贴板被拒绝时提供手动复制", async () => {
  const user = userEvent.setup();
  const write = vi
    .spyOn(navigator.clipboard, "writeText")
    .mockRejectedValueOnce(new Error("denied"));
  try {
    render(<LiveSummary summary={{ ...report, sections: report.sections.slice(0, 1) }} />);
    expect(screen.queryByText("重点话题")).toBeNull();
    await user.click(screen.getByRole("button", { name: "复制整场总结" }));
    expect(await screen.findByLabelText("待复制内容")).toHaveValue(write.mock.calls[0]?.[0]);
  } finally {
    write.mockRestore();
  }
});

it("分章汇编标题在阅读和复制时保持一致，隐藏状态、缺失范围和多条引用", async () => {
  const user = userEvent.setup();
  const block = { ...report.brief, anchor_ids: ["a", "b"] };
  render(
    <LiveSummary
      summary={{
        ...report,
        title: "整场总结 · 分章汇编",
        brief: block,
        sections: [block],
        partial: true,
        limitations: ["核验提示"],
        gaps: [{ start_ms: 0, end_ms: null, precision: "UNKNOWN", reason: "TAIL_UNVERIFIED" }],
      }}
    />,
  );
  expect(screen.getByRole("heading", { name: "总结标题" })).toBeVisible();
  expect(screen.getByRole("article")).not.toHaveTextContent(
    /分章汇编|部分完成|转写覆盖|版本|核验提示|缺失范围|原文引用/,
  );
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(await navigator.clipboard.readText()).toBe(
    "总结标题\n\n核心摘要\n第一点\n第二点\n\n一、核心摘要\n第一点\n第二点",
  );
});
