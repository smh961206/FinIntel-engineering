import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import type { ApiSchemas } from "../../api/client";
import { readingSummary } from "./digestText";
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

it("旧汇编的相邻资金观察和三段详述共用编号，跨章节不回并", async () => {
  const user = userEvent.setup();
  const sections = [
    "资金观察｜早盘流入",
    "资金观察 | 午间变化",
    "详述｜资金观察｜尾盘流出",
    "风险提示",
    "详述｜资金观察｜收盘核对",
  ].map((heading, i) => ({ heading, text: `证据${i}。`, anchor_ids: [`a${i}`] }));
  const source = { ...report, partial: true, sections };
  const projected = readingSummary(source);
  expect(projected.sections.map((row) => row.anchor_ids)).toEqual(
    sections.map((row) => row.anchor_ids),
  );
  expect(source.sections[0]?.heading).toBe("资金观察｜早盘流入");
  render(<LiveSummary summary={source} />);
  expect(screen.getAllByRole("heading", { level: 3 }).map((item) => item.textContent)).toEqual([
    "一、资金观察",
    "二、风险提示",
    "三、资金观察",
  ]);
  await user.type(screen.getByRole("searchbox"), "午间变化");
  expect(screen.getByText("午间变化", { selector: "mark" })).toHaveAttribute("data-current");
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(await navigator.clipboard.readText()).toContain(
    "一、资金观察\n1. 早盘流入\n证据0。\n2. 午间变化\n证据1。\n3. 尾盘流出\n证据2。\n\n二、风险提示\n证据3。\n\n三、资金观察\n收盘核对\n证据4。",
  );
});

it("无旧状态标记也能识别成对的两段标题，孤立竖线、引语和摘录不拆", () => {
  const headings = [
    "资金观察｜增量",
    "资金观察｜存量",
    "普通｜完整标题",
    "“甲｜乙”",
    "“甲｜丙”",
    "逐字稿原文｜话题一",
    "逐字稿原文｜话题二",
    "详述｜仅有主标题",
    "详述｜残缺字段",
  ];
  const sections = headings.map((heading) => ({ ...report.brief, heading }));
  const reading = readingSummary({ ...report, sections });
  expect(reading.sections.map((row) => row.heading)).toEqual([
    "详述｜资金观察｜增量",
    "详述｜资金观察｜存量",
    ...headings.slice(2),
  ]);
});

it("日常对话概览省去纯范围栏目，原稿仍可检索和复制全部原话及原始顺序", async () => {
  const user = userEvent.setup();
  const source = {
    ...report,
    title: "家庭聚餐",
    brief: { ...report.brief, text: "博主分享了聚餐安排。本场直播不涉及财经话题。" },
    sections: [
      { heading: "结论｜内容范围", text: "无财经内容。", anchor_ids: ["a"] },
      { heading: "专题｜闲聊", text: "未出现证券市场投资表述。", anchor_ids: ["b"] },
      { heading: "回应｜晚餐时间", text: "周六晚上见，不涉及财经话题。", anchor_ids: ["c"] },
    ],
    limitations: ["仅据逐字稿整理"],
  };
  const reading = readingSummary(source);
  expect(reading.sections.map((row) => row.anchor_ids)).toEqual([["a"], ["b"], ["c"]]);
  expect(reading.limitations).toEqual(source.limitations);
  render(<LiveSummary summary={source} />);
  const article = screen.getByRole("article");
  expect(article).toHaveTextContent("博主分享了聚餐安排。");
  expect(article).toHaveTextContent("周六晚上见。");
  expect(article).not.toHaveTextContent(/财经|证券市场|核心结论|重点专题/);
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(await navigator.clipboard.readText()).not.toMatch(/财经|证券市场/);
  await user.click(screen.getByRole("button", { name: "查看原稿" }));
  await user.type(screen.getByRole("searchbox"), "不涉及财经话题");
  expect(screen.getAllByText("不涉及财经话题", { selector: "mark" })).toHaveLength(2);
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "复制总结原稿" }));
  expect(await navigator.clipboard.readText()).toBe(
    [
      source.title,
      ...[source.brief, ...source.sections].map((row) => row.heading + "\n" + row.text),
    ].join("\n\n"),
  );
  await user.click(screen.getByRole("button", { name: "返回概览" }));
  expect(article).not.toHaveTextContent("无财经内容");
});

it("不把投资风险、引语、条件和原文摘录当作日常对话的范围套话", () => {
  const sections = [
    "不建议买入。不要追高。",
    "未出现证券市场投资表述，不能据此判断风险。",
    "若不涉及财经话题，仍须遵守披露要求。",
    "博主说“不涉及财经话题。未出现证券市场投资表述。”",
    "不涉及财经话题？",
    "无财经内容。",
  ].map((text, i) => ({
    heading: i === 5 ? "逐字稿原文" : "风险提示",
    text,
    anchor_ids: [String(i)],
  }));
  expect(readingSummary({ ...report, sections }).sections).toEqual(sections);
});

it("极短场只有范围说明时最多展示一次，保留原稿入口", () => {
  const brief = { ...report.brief, text: "未涉及财经内容。未出现证券市场投资表述。" };
  render(
    <LiveSummary
      summary={{
        ...report,
        title: "整场总结",
        brief,
        sections: [{ ...brief, heading: "专题｜内容" }],
      }}
    />,
  );
  expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent("整场总结");
  expect(screen.getByText("未涉及财经内容。")).toBeVisible();
  expect(screen.getByRole("article")).not.toHaveTextContent("未出现证券市场投资表述");
  expect(screen.queryByRole("heading", { level: 3 })).toBeNull();
  expect(screen.getByRole("button", { name: "查看原稿" })).toBeVisible();
});

it("长稿先读结论和例证，折叠时完整复制，循环检索仅展开当前命中区域", async () => {
  const user = userEvent.setup();
  const sections = [
    "结论｜判断依据",
    "结论｜适用情形",
    "结论｜其他限制",
    "专题｜案例甲",
    "专题｜案例乙",
    "专题｜案例丙",
    "要点｜补充",
    "回应｜现场提问",
    "详述｜资金观察｜开盘",
    "详述｜资金观察｜尾盘",
  ].map((heading, i) => ({ heading, text: `证据${i}。`, anchor_ids: [String(i)] }));
  render(<LiveSummary summary={{ ...report, sections }} />);
  expect(screen.getByText("判断依据：")).toBeVisible();
  expect(screen.getByRole("heading", { name: /01.*案例甲/ })).toBeVisible();
  const extra = screen.getByText("证据2。").closest("details");
  const examples = screen.getByText("证据5。").closest("details");
  const detail = screen.getByText("证据9。").closest("details");
  expect(extra?.open).toBe(false);
  expect(examples?.open).toBe(false);
  expect(detail?.open).toBe(false);
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const copied = await navigator.clipboard.readText();
  expect(copied.match(/证据\d。/gu)).toEqual(sections.map((row) => row.text));
  expect(copied).not.toMatch(/查看完整详述|收起|查看其余/);
  const search = screen.getByRole("searchbox");
  await user.type(search, "证据");
  await user.keyboard("{Shift>}{Enter}{/Shift}");
  expect(detail?.open).toBe(true);
  expect(examples?.open).toBe(false);
  expect(extra?.open).toBe(false);
  expect(detail?.querySelector("mark[data-current]")).toHaveTextContent("证据");
  await user.keyboard("{Escape}");
  expect(screen.getByText("证据9。")).toBeVisible();
  await user.clear(search);
  await user.type(search, "案例丙");
  expect(examples?.open).toBe(true);
  await user.keyboard("{Escape}");
  expect(screen.getByRole("heading", { name: /03.*案例丙/ })).toBeVisible();
  const toggle = extra?.querySelector("summary");
  if (!toggle) throw new Error("缺少更多结论的展开入口");
  await user.click(toggle);
  expect(extra?.open).toBe(true);
  await user.click(toggle);
  expect(extra?.open).toBe(false);
});

it("超长旧稿按整节展开，查看原稿保留段落和数值，短稿没有空折叠", async () => {
  const user = userEvent.setup();
  const text = "若未能确认风险，不建议买入。".repeat(60) + "收盘为 2,345.67 点。";
  const row = { heading: "逐字稿原文", text, anchor_ids: ["ref"] };
  const { rerender } = render(<LiveSummary summary={{ ...report, sections: [row] }} />);
  expect(screen.getByText(text).closest("details")?.open).toBe(false);
  await user.click(screen.getByRole("button", { name: "查看原稿" }));
  expect(screen.getByText(text)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "返回概览" }));
  rerender(<LiveSummary summary={report} />);
  expect(screen.getByRole("article").querySelector("details")).toBeNull();
});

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

it("下播分章汇编按已校验的栏目展示概览，保留普通分章和原文，搜索与复制一致", async () => {
  const user = userEvent.setup();
  const sections = [
    ["分章补充 · 家庭聚餐", "开场提到聚会安排。"],
    ["结论｜市场情绪", "主播指出情绪低迷。"],
    ["专题| 宽基指数", "宽基成交活跃。"],
    ["结论 | 风险偏好", "短期仍有不确定性。"],
    ["专题｜市场调整", "市场延续回调。"],
    ["分章补充 · 逐字稿摘录", "本窗主播说。主播说。"],
    ["后续观察", "等待后续变化。"],
  ].map(([heading = "", text = ""], i) => ({ heading, text, anchor_ids: [String(i)] }));
  const source = {
    ...report,
    title: "下播分章汇编",
    brief: { ...report.brief, text: "情绪与资金变化。" },
    partial: true,
    limitations: ["概览或详述未完成，以下仅按已校验的分章和原文引用汇编。"],
    sections,
  };
  render(<LiveSummary summary={source} liveTitle="直播回顾" />);
  expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent("宽基指数、市场调整");
  expect(screen.getByText("主题摘要：")).toBeVisible();
  expect(screen.getByRole("heading", { name: "核心结论" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "重点专题" })).toBeVisible();
  expect(screen.getByRole("heading", { name: /01.*宽基指数/ })).toBeVisible();
  expect(screen.getByRole("heading", { name: /02.*市场调整/ })).toBeVisible();
  expect(screen.getByRole("heading", { name: "一、家庭聚餐" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "二、逐字稿摘录" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "三、后续观察" })).toBeVisible();
  expect(screen.getByRole("article")).not.toHaveTextContent(/分章补充|下播分章汇编|[|｜]/u);
  await user.type(screen.getByRole("searchbox"), "博主指出");
  expect(screen.getByText("博主指出", { selector: "mark" })).toHaveAttribute("data-current");
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const copied = await navigator.clipboard.readText();
  expect(copied).toMatch(
    /直播回顾.*宽基指数、市场调整.*主题摘要.*核心结论.*博主指出.*重点专题.*一、家庭聚餐.*本窗主播说。主播说。.*三、后续观察/s,
  );
  expect(copied).not.toMatch(/分章补充|下播分章汇编|[|｜]/u);
  expect(copied.split("宽基成交活跃。")).toHaveLength(2);
  expect(source.title).toBe("下播分章汇编");
  expect(source.brief.heading).toBe("核心摘要");
  expect(source.sections[0]?.heading).toBe("分章补充 · 家庭聚餐");
});

it("新稿混排时仅按完整协议处理栏目，未知标签和多余字段保留原文", () => {
  const sections = [
    "详述 | 市场 | 走势",
    "专题｜风险｜附注",
    "普通｜完整表述",
    "详述｜仅有大标题",
    "结论｜",
    "“主播|主播”",
  ].map((heading) => ({ ...report.brief, heading }));
  render(
    <LiveSummary
      summary={{ ...report, brief: { ...report.brief, heading: "主题摘要" }, sections }}
    />,
  );
  expect(screen.getByRole("heading", { name: "一、市场" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "走势" })).toBeVisible();
  expect(screen.queryByRole("heading", { name: "重点专题" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "核心结论" })).toBeNull();
  expect(screen.getByRole("article")).toHaveTextContent("二、专题｜风险｜附注");
  expect(screen.getByRole("article")).toHaveTextContent("三、普通｜完整表述");
  expect(screen.getByRole("article")).toHaveTextContent("四、详述｜仅有大标题");
  expect(screen.getByRole("article")).toHaveTextContent("五、结论｜");
  expect(screen.getByRole("article")).toHaveTextContent("六、“主播|主播”");
});

it("汇编仅合并原文、栏目和非空引用都相同的栏目副本，保留同名分章和不同出处", async () => {
  const user = userEvent.setup();
  const row = { heading: "专题｜市场", text: "成交活跃。", anchor_ids: ["a"] };
  const ordinary = { ...row, heading: "分章补充 · 市场", text: "开场回顾。" };
  const sections = [
    row,
    { ...row, heading: "专题 | 市场" },
    { ...row, anchor_ids: ["b"] },
    { ...row, heading: "结论｜方向", text: "主播仍在观望。" },
    { ...row, heading: "结论｜方向", text: "博主仍在观望。" },
    ordinary,
    ordinary,
  ];
  const source = { ...report, partial: true, sections };
  render(<LiveSummary summary={source} />);
  expect(screen.getAllByText("成交活跃。")).toHaveLength(2);
  expect(screen.getByRole("heading", { name: "一、市场" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "二、市场" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const copy = await navigator.clipboard.readText();
  for (const text of ["成交活跃。", "博主仍在观望。", "开场回顾。"]) {
    expect(copy.split(text)).toHaveLength(3);
  }
  expect(source.sections).toHaveLength(7);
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

it("总结保留循环搜索，已登记引用不显示播放时间或定位按钮", async () => {
  const user = userEvent.setup();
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
    />,
  );
  expect(screen.queryByRole("button", { name: /定位总结录像/ })).toBeNull();
  expect(screen.queryByText(/00:00:03/)).toBeNull();
  const search = screen.getByRole("searchbox", { name: "搜索整场总结" });
  await user.type(search, "补充说明。");
  const hits = screen.getAllByText("补充说明。", { selector: "mark" });
  expect(hits).toHaveLength(4);
  await user.keyboard("{Shift>}{Enter}{/Shift}");
  expect(hits[3]).toHaveAttribute("data-current");
  await user.keyboard("{Enter}");
  expect(hits[0]).toHaveAttribute("data-current");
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
