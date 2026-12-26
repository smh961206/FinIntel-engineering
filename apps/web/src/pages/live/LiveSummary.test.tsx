import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import type { ApiSchemas } from "../../api/client";
import { LiveSummary } from "./LiveSummary";

const report: ApiSchemas["LiveTranscriptSummary"] = {
  session_id: "session",
  content_id: "content",
  task_id: null,
  version: "a".repeat(64),
  title: "市场情绪与资产配置",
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

it("历史章节不按位置虚构专题和互动，保留完整复制", async () => {
  const user = userEvent.setup();
  render(<LiveSummary summary={report} liveTitle="夜间复盘直播" />);
  expect(screen.queryByText("夜间复盘直播")).toBeNull();
  expect(screen.getByRole("heading", { name: report.title })).toBeVisible();
  expect(screen.queryByText("图文总结")).toBeNull();
  expect(screen.queryByText("已完成")).toBeNull();
  expect(screen.queryByRole("link", { name: "查看生成任务" })).toBeNull();
  expect(screen.getByText(/第二点/)).toBeVisible();
  expect(screen.queryByRole("table")).toBeNull();
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const text = await navigator.clipboard.readText();
  expect(text.split("\n")[0]).toBe("夜间复盘直播");
  expect(text.split("\n")[2]).toBe(report.title);
  expect(text).toContain("四、收尾\n收尾的内容。补充说明。");
  expect(text.match(/补充说明/g)).toHaveLength(4);
});

it("正式报告不显示生成任务入口，复制正文不含任务信息", async () => {
  const user = userEvent.setup();
  const taskId = "11111111-2222-4333-8444-555555555555";
  render(<LiveSummary summary={{ ...report, task_id: taskId }} />);
  expect(screen.queryByRole("link", { name: "查看生成任务" })).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
  expect(screen.getByRole("article")).not.toHaveTextContent(/生成任务|任务详情|查看任务/);
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(await navigator.clipboard.readText()).not.toContain(taskId);
});

it("短总结隐藏空概览，剪贴板被拒绝时提供手动复制", async () => {
  const user = userEvent.setup();
  const write = vi
    .spyOn(navigator.clipboard, "writeText")
    .mockRejectedValueOnce(new Error("denied"));
  try {
    render(<LiveSummary summary={{ ...report, sections: report.sections.slice(0, 1) }} />);
    expect(screen.queryByText("重点专题")).toBeNull();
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
  expect(screen.getByRole("heading", { name: "第一点" })).toBeVisible();
  expect(screen.getByRole("article")).not.toHaveTextContent(
    /分章汇编|部分完成|转写覆盖|版本|核验提示|缺失范围|原文引用/,
  );
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(await navigator.clipboard.readText()).toBe(
    "第一点\n\n核心摘要\n第一点\n第二点\n\n一、核心摘要\n第一点\n第二点",
  );
});

it("在同一工作台切换不同直播时按内容提炼标题，复制首行与页面同步", async () => {
  const user = userEvent.setup();
  function show(title: string, topics: string[]) {
    return (
      <LiveSummary
        summary={{
          ...report,
          title,
          sections: topics.map((heading) => ({ ...report.brief, heading })),
        }}
      />
    );
  }
  const { rerender } = render(
    show("整场总结 · 分章汇编", [
      "开场",
      "基金定投与风险控制",
      "基金费率",
      "风险控制与组合配置",
      "资产配置",
    ]),
  );
  const heading = screen.getByRole("heading", { level: 2 });
  expect(heading).toHaveTextContent(/基金|风险控制|配置/);
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect((await navigator.clipboard.readText()).split("\n")[0]).toBe(heading.textContent);
  rerender(show("总结标题", ["新能源汽车供应链", "动力电池价格"]));
  expect(heading).toHaveTextContent("新能源汽车供应链、动力电池价格");
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect((await navigator.clipboard.readText()).split("\n")[0]).toBe(heading.textContent);
  rerender(show("直播总结", ["春季茶园管理"]));
  expect(heading).toHaveTextContent("春季茶园管理");
});

it("专题版按语义归组，复制顺序一致，不输出协议前缀或发言人", async () => {
  const user = userEvent.setup();
  const sections = [
    "回应｜网友问题",
    "详述｜风险与收益｜波动",
    "专题｜仓位",
    "结论｜风险",
    "要点｜前提",
    "详述｜风险与收益｜期限",
    "专题｜估值",
    "详述｜首本书往事｜从无人问津到首次售出",
  ].map((heading, i) => ({ heading, text: "内容" + String(i), anchor_ids: [] }));
  render(
    <LiveSummary
      summary={{ ...report, brief: { ...report.brief, heading: "主题摘要" }, sections }}
    />,
  );
  expect(screen.getByRole("heading", { name: "核心结论" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "一、风险与收益" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "2. 期限" })).toBeVisible();
  expect(screen.getByRole("table", { name: "互动与回应" })).toHaveTextContent("网友问题内容0");
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const copied = await navigator.clipboard.readText();
  expect(copied).toMatch(
    /主题摘要.*核心结论.*重点专题.*补充要点.*互动与回应.*一、风险与收益.*2\. 期限/s,
  );
  expect(screen.getByRole("heading", { name: "从无人问津到首次售出" })).toBeVisible();
  expect(copied).toContain("二、首本书往事\n从无人问津到首次售出\n内容7");
  expect(copied).not.toMatch(/发言人|说话人|｜/);
  for (const { text } of sections) expect(copied.split(text)).toHaveLength(2);
});

it("只有一个重点专题时不显示序号，多个专题继续编号", () => {
  function topic(label: string) {
    return { heading: "专题｜" + label, text: label + "的论据", anchor_ids: [] };
  }
  const { rerender } = render(
    <LiveSummary
      summary={{
        ...report,
        brief: { ...report.brief, heading: "主题摘要" },
        sections: [topic("恒科关联")],
      }}
    />,
  );
  const single = screen.getByRole("heading", { name: "恒科关联", level: 4 });
  expect(single).toBeVisible();
  expect(single).not.toHaveTextContent(/\d{2}/);
  expect(screen.queryByText("01")).toBeNull();

  rerender(
    <LiveSummary
      summary={{
        ...report,
        brief: { ...report.brief, heading: "主题摘要" },
        sections: [topic("恒科关联"), topic("黄金见顶")],
      }}
    />,
  );
  const group = screen.getByRole("heading", { name: "重点专题", level: 3 }).closest("section");
  if (!group) throw new Error("缺少重点专题分区");
  expect(within(group).getByText("01")).toBeVisible();
  expect(within(group).getByText("02")).toBeVisible();
  expect(within(group).getByRole("heading", { name: /01.*恒科关联/, level: 4 })).toBeVisible();
  expect(within(group).getByRole("heading", { name: /02.*黄金见顶/, level: 4 })).toBeVisible();
});

it("复制整场总结时带上直播标题，页签仍只显示主旨标题", async () => {
  const user = userEvent.setup();
  render(<LiveSummary summary={report} liveTitle="李大霄正在直播" />);
  expect(screen.queryByText("李大霄正在直播")).toBeNull();
  expect(screen.getByRole("heading", { name: report.title })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(
    (await navigator.clipboard.readText()).startsWith("李大霄正在直播\n\n" + report.title),
  ).toBe(true);
});

it("直播标题缺失时页签不改显示，复制首行写未获取", async () => {
  const user = userEvent.setup();
  render(<LiveSummary summary={report} liveTitle="直播标题未获取" />);
  expect(screen.queryByText("直播标题未获取")).toBeNull();
  expect(screen.getByRole("heading", { name: report.title })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect((await navigator.clipboard.readText()).split("\n")[0]).toBe("直播标题未获取");
});

it("直播标题与总结主旨相同时复制不重复该标题", async () => {
  const user = userEvent.setup();
  render(<LiveSummary summary={report} liveTitle={report.title} />);
  expect(screen.getByRole("heading", { name: report.title })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect((await navigator.clipboard.readText()).split("\n")[0]).toBe(report.title);
});

it("总结匹配循环并只定位同一段落可播放的已登记引用", async () => {
  const user = userEvent.setup();
  const seek = vi.fn();
  const citations = ["gap", "playable"].map((anchor_id, i) => ({
    anchor_id,
    start_ms: i * 3200,
    end_ms: i * 3200 + 1000,
    raw_version_id: "v",
    corrected_version_id: null,
    raw_text: "",
    text: "",
    precision: "interval",
  }));
  render(
    <LiveSummary
      summary={{
        ...report,
        citations,
        brief: { ...report.brief, anchor_ids: ["unknown", "gap", "playable"] },
      }}
      onSeek={seek}
      canSeek={(ms) => ms > 0}
    />,
  );
  await user.click(screen.getByRole("button", { name: "定位总结录像 00:00:03" }));
  expect(seek).toHaveBeenCalledWith(3200);
  const search = screen.getByRole("searchbox", { name: "搜索整场总结" });
  await user.type(search, "补充说明。");
  const hits = screen.getAllByText("补充说明。", { selector: "mark" });
  expect(hits).toHaveLength(4);
  await user.keyboard("{Shift>}{Enter}{/Shift}");
  expect(hits[3]).toHaveAttribute("data-current");
  await user.keyboard("{Enter}");
  expect(hits[0]).toHaveAttribute("data-current");
  expect(seek).toHaveBeenCalledTimes(1);
});

it("总结搜索和复制共用阅读正文，保留原文摘录及原始报告", async () => {
  const user = userEvent.setup();
  const brief = { ...report.brief, text: "本窗主播谈到政策窗口。未给出证券、数字或来源。" };
  const source = {
    ...report,
    brief,
    sections: [{ heading: "逐字稿原文", text: "主播说本窗。", anchor_ids: [] }],
  };
  render(<LiveSummary summary={source} />);
  const search = screen.getByRole("searchbox", { name: "搜索整场总结" });
  await user.type(search, "博主");
  expect(screen.getByText("博主", { selector: "mark" })).toHaveAttribute("data-current");
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const copy = await navigator.clipboard.readText();
  expect(copy).toContain("博主谈到政策窗口。");
  expect(copy).not.toContain("未给出证券");
  expect(copy).toContain("主播说本窗。");
  expect(source.brief.text).toContain("本窗主播");
});

it("分章汇编、数字复核和模型失败的原文摘录在阅读、搜索与复制中保持一致", async () => {
  const user = userEvent.setup();
  const original = "本窗主播说。主播说。未给出代码、来源或口径。";
  const source = {
    ...report,
    title: "主播谈政策窗口",
    brief: { ...report.brief, text: "原文摘录：" + original },
    sections: [
      { ...report.brief, text: "逐字稿摘录 · " + original },
      { ...report.brief, text: "模型总结未完成，以下按原文顺序保留本窗逐字稿：" + original },
      {
        ...report.brief,
        heading: "本窗主播判断",
        text: "本窗主播未确认规模。未给出标的、数据或口径。",
      },
    ],
  };
  render(<LiveSummary summary={source} />);
  expect(screen.getByRole("heading", { name: "博主谈政策窗口" })).toBeVisible();
  await user.type(screen.getByRole("searchbox", { name: "搜索整场总结" }), "本窗主播");
  expect(screen.getAllByText("本窗主播", { selector: "mark" })).toHaveLength(3);
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const copy = await navigator.clipboard.readText();
  expect(copy.split(original)).toHaveLength(4);
  expect(copy).toContain("模型总结未完成，以下按原文顺序保留逐字稿：" + original);
  expect(copy).toContain("博主判断\n博主未确认规模。");
  expect(copy).not.toContain("未给出标的");
});

it("称谓统一后同名的普通章节仍按发言顺序阅读和复制", async () => {
  const user = userEvent.setup();
  const sections = [
    ["主播判断", "早盘预计上涨。"],
    ["风险提示", "午间条件变化。"],
    ["博主判断", "尾盘转为谨慎。"],
  ].map(([heading = "", text = ""]) => ({ heading, text, anchor_ids: [] }));
  render(<LiveSummary summary={{ ...report, sections }} />);
  expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual([
    "一、博主判断",
    "二、风险提示",
    "三、博主判断",
  ]);
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(await navigator.clipboard.readText()).toMatch(
    /早盘预计上涨。.*午间条件变化。.*尾盘转为谨慎。/s,
  );
});
