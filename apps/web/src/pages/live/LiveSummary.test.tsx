import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import type { ApiSchemas } from "../../api/client";
import { readingSummary, summaryHighlights } from "./digestText";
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

it("旧汇编保留同主题的完整层级与引用，概览不拼入详述", () => {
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
  expect(projected.sections.map((item) => item.heading)).toEqual([
    "详述｜资金观察｜早盘流入",
    "详述｜资金观察｜午间变化",
    "详述｜资金观察｜尾盘流出",
    "风险提示",
    "详述｜资金观察｜收盘核对",
  ]);
  expect(summaryHighlights(source).points).toEqual([]);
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

it("日常对话省去范围套话，可用互动单独显示，保留报告与引用", async () => {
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
  expect(within(article).getByRole("table")).toHaveTextContent("周六晚上见。");
  expect(article).not.toHaveTextContent(/财经|证券市场|核心结论|重点专题/);
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(await navigator.clipboard.readText()).not.toMatch(/财经|证券市场/);
  expect(screen.queryByRole("button", { name: "查看原稿" })).toBeNull();
  expect(source.brief.text).toContain("不涉及财经话题");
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

it("极短场只有范围说明时最多展示一次，无原稿入口", () => {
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
  expect(screen.queryByRole("button", { name: "查看原稿" })).toBeNull();
});

it.each([false, true])(
  "混排长稿分栏展示已选内容，搜索、复制不带原话或冗长分章，旧汇编 %s",
  async (partial) => {
    const user = userEvent.setup();
    const original = "上午的情况还是稳的啊。大家有没有注意？".repeat(120);
    const sections = [
      ["原文｜收尾片段", "逐字稿此处只留下“就给大家”这一句。"],
      ["逐字稿原文", original],
      ["分章补充 · 逐字稿摘录", "旧版摘录"],
      ["专题｜市场", "专题说明。"],
      ["专题｜估值", "需要核实。仍有风险。"],
      ["要点｜其他", "补充细节。"],
      ["详述｜资金｜去向", "长篇细节。"],
      ["回应｜提问", "互动内容。"],
      ["结论｜条件", "如果未突破 3,550 点，仍不宜追高。"],
      ["结论 | 条件", "如果未突破 3,550 点，仍不宜追高。"],
      ["结论｜观察", "口径未确认。"],
      ["结论｜风险", "重要条件".repeat(120) + "不能忽略。"],
      ...Array.from({ length: 35 }, (_, n) => ["分章" + String(n), "逐段回顾" + String(n)]),
    ].map(([heading = "", text = ""], i) => ({ heading, text, anchor_ids: [String(i)] }));
    const source = { ...report, partial, sections };
    const snapshot = structuredClone(source);
    render(<LiveSummary summary={source} />);
    const article = screen.getByRole("article");
    const expected = [
      "条件：如果未突破 3,550 点，仍不宜追高。",
      "观察：口径未确认。",
      "专题说明。",
      "需要核实。",
      "仍有风险。",
      "其他：补充细节。",
      "长篇细节。",
    ];
    expect(
      within(article)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(expected);
    expect(article.querySelector("details")).toBeNull();
    expect(article).not.toHaveTextContent(/逐字稿|原文|收尾|旧版|重要条件|上午|逐段回顾/);
    expect(screen.queryByRole("button", { name: "查看原稿" })).toBeNull();
    const search = screen.getByRole("searchbox");
    expect(within(article).getByRole("table")).toHaveTextContent("互动内容。");
    expect(
      within(article)
        .getAllByRole("heading")
        .map((item) => item.textContent),
    ).toEqual([
      report.title,
      "核心结论",
      "重点专题",
      "01市场",
      "02估值",
      "补充要点",
      "网友互动与回应",
      "一、资金",
      "1. 去向",
    ]);
    expect(within(article).queryByText(/^共 \d+ 章$/u)).toBeNull();
    expect(within(article).getByText("01")).toHaveClass("bg-topic-primary");
    expect(within(article).getByText("02")).toHaveClass("bg-topic-secondary");
    await user.type(search, "长篇细节");
    expect(article.querySelector("mark")).toHaveTextContent("长篇细节");
    await user.keyboard("{Escape}");
    await user.type(search, "上午");
    expect(article.querySelector("mark")).toBeNull();
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "复制整场总结" }));
    expect(await navigator.clipboard.readText()).toBe(
      [
        report.title,
        "主题摘要：" + report.brief.text,
        "核心结论\n- 条件：如果未突破 3,550 点，仍不宜追高。\n- 观察：口径未确认。",
        "重点专题\n01 市场\n- 专题说明。\n02 估值\n- 需要核实。\n- 仍有风险。",
        "补充要点\n- 其他：补充细节。",
        "网友互动与回应\n互动主题\t具体内容与回应\n提问\t互动内容。",
        "一、资金\n1. 去向\n- 长篇细节。",
      ].join("\n\n"),
    );
    expect(source).toEqual(snapshot);
  },
);

it.each(["逐字稿摘录", "下播分章汇编", "整场总结"])(
  "只有原文时明确没有可读总结，不拿证据生成标题 %s",
  (title) => {
    const raw = "未经概括的文字。";
    const source = {
      ...report,
      title,
      brief: { ...report.brief, text: "原文摘录：" + raw },
      sections: [
        "逐字稿原文",
        "分章补充 · 逐字稿摘录",
        "原文 | 尾声",
        "结论｜逐字稿原文",
        "逐字稿摘录（主题待重建）",
      ].map((heading) => ({ ...report.brief, heading, text: raw })),
    };
    render(<LiveSummary summary={source} />);
    expect(screen.getByRole("status")).toHaveTextContent("暂无可用总结");
    expect(screen.queryByText(/未经概括/)).toBeNull();
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  },
);

it("过长的摘要或单项整条跳过，不截断条件，旧稿无摘要时提取短要点", () => {
  const brief = { ...report.brief, text: "数字与限制".repeat(100) + "不建议买入。" };
  const text = "若下跌 5%，仍不建议追高。";
  const point = { ...brief, heading: "判断", text };
  const summary = summaryHighlights({ ...report, brief, sections: [brief, point] });
  expect(summary.lead).toBe("");
  expect(summary.points).toEqual(["判断：" + text]);
  const full = summaryHighlights({
    ...report,
    brief: { ...brief, text: "甲".repeat(348) },
    sections: [{ ...point, heading: "结论｜风险" }],
  });
  expect(full.points).toEqual([]);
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
  expect(screen.getByRole("heading", { name: "整场总结" })).toBeVisible();
  expect(screen.getByRole("article")).not.toHaveTextContent(
    /分章汇编|部分完成|转写覆盖|版本|核验提示|缺失范围|原文引用/,
  );
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(await navigator.clipboard.readText()).toBe("整场总结\n\n主题摘要：第一点\n第二点");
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

it("相同表述只展示一次，不改动不同来源及详述的引用", () => {
  const row = { heading: "结论｜市场", text: "成交活跃。", anchor_ids: ["a"] };
  const source = {
    ...report,
    partial: true,
    sections: [
      row,
      { ...row, heading: "结论 | 市场" },
      { ...row, anchor_ids: ["b"] },
      { ...row, heading: "详述｜市场｜早盘", text: "上午细节。" },
    ],
  };
  expect(readingSummary(source).sections.map((s) => s.anchor_ids)).toEqual([["a"], ["b"], ["a"]]);
  expect(summaryHighlights(source).points).toEqual(["市场：成交活跃。"]);
  expect(source.sections).toHaveLength(4);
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
  await user.type(search, "点");
  const hits = screen.getAllByText("点", { selector: "mark" });
  expect(hits).toHaveLength(2);
  await user.keyboard("{Shift>}{Enter}{/Shift}");
  expect(hits[1]).toHaveAttribute("data-current");
  await user.keyboard("{Enter}");
  expect(hits[0]).toHaveAttribute("data-current");
});

it("总结搜索和复制共用阅读正文，排除原文摘录并保留原始报告", async () => {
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
  expect(copy).not.toContain("主播说本窗。");
  expect(source.brief.text).toContain("本窗主播");
});

it("排除分章汇编、数字复核和模型失败的原文摘录", async () => {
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
  expect(screen.queryByText("本窗主播", { selector: "mark" })).toBeNull();
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const copy = await navigator.clipboard.readText();
  expect(copy).not.toContain(original);
  expect(copy).not.toMatch(/模型总结未完成|逐字稿摘录/);
  expect(copy).toContain("博主判断：博主未确认规模。");
  expect(copy).not.toContain("未给出标的");
});

it.each([true, false])(
  "范围标题与正文去重，保留条件和否定，原始数据不变，旧汇编 %s",
  async (legacy) => {
    const user = userEvent.setup();
    const scope = "本场直播没有涉及任何财经内容。";
    const sections = [
      {
        heading: legacy ? "分章补充 · 无财经内容" : "结论｜无财经内容",
        text: "周六上午九点集合。" + scope,
        anchor_ids: ["a"],
      },
      {
        heading: legacy ? "无财经内容｜午餐" : "详述｜无财经内容｜午餐",
        text: "每人自费 35 元。",
        anchor_ids: ["b"],
      },
      {
        heading: legacy ? "无财经内容｜返程" : "详述｜无财经内容｜返程",
        text: "坐地铁返程，没有涉及财经内容。",
        anchor_ids: ["c"],
      },
      { heading: "专题｜无财经内容", text: scope, anchor_ids: ["d"] },
      {
        heading: "专题｜仓位管理",
        text: "不建议满仓，若跌幅超过 5% 需注意风险。",
        anchor_ids: ["e"],
      },
    ];
    const source = {
      ...report,
      partial: legacy,
      title: "无财经内容",
      brief: { ...report.brief, text: scope },
      sections,
    };
    const original = structuredClone(source);
    const view = readingSummary(source);
    expect(view.sections.map((item) => item.anchor_ids)).toEqual(
      sections.map((item) => item.anchor_ids),
    );
    render(<LiveSummary summary={source} />);
    const article = screen.getByRole("article");
    expect(article).not.toHaveTextContent(/无财经内容|没有涉及|核心结论/);
    expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent("仓位管理");
    await user.click(screen.getByRole("button", { name: "复制整场总结" }));
    const copy = await navigator.clipboard.readText();
    expect(copy).not.toMatch(/无财经内容|没有涉及|核心结论/);
    expect(copy).toContain("不建议满仓，若跌幅超过 5% 需注意风险。");
    expect(view.sections.map((row) => row.text)).toEqual([
      "周六上午九点集合。",
      "每人自费 35 元。",
      "坐地铁返程。",
      "",
      "不建议满仓，若跌幅超过 5% 需注意风险。",
    ]);
    expect(source).toEqual(original);
  },
);

it("全是范围说明时只留一条，不产生空栏目，真实缺口和引用不被改写", () => {
  const text = "本场直播没有涉及任何财经内容。无财经内容。";
  const source = {
    ...report,
    title: "没有涉及财经内容",
    brief: { heading: "无财经内容", text, anchor_ids: ["a"] },
    sections: ["结论｜无财经内容", "专题｜无财经内容", "内容范围"].map((heading) => ({
      heading,
      text,
      anchor_ids: ["a"],
    })),
    gaps: [{ start_ms: 100, end_ms: 200, reason: "AUDIO_MISSING", precision: "SEGMENT" }],
    limitations: ["录制缺口无法复原。"],
  };
  const reading = readingSummary(source);
  expect(reading.gaps).toEqual(source.gaps);
  expect(reading.limitations).toEqual(source.limitations);
  expect(reading.sections).toHaveLength(3);
  render(<LiveSummary summary={source} />);
  const article = screen.getByRole("article");
  expect(article.textContent.match(/财经内容/gu)).toHaveLength(1);
  expect(within(article).getAllByRole("heading")).toHaveLength(1);
  expect(article.querySelector("details")).toBeNull();
});

it("原话、范围疑问、条件和带否定的财经观点不属于可消去的标题或说明", () => {
  const sections = [
    ["逐字稿原文", "本场直播没有涉及任何财经内容。"],
    ["专题｜没有涉及财经内容？", "博主问“本场直播没有涉及任何财经内容？”"],
    ["回应｜不涉及证券投资建议", "若没有涉及财经内容，也不能据此排除风险。"],
    ["结论｜资金没有涉及地产板块", "公司公告没有涉及财经内容。"],
    ["要点｜缺失区间", "音频缺失，无法判断是否涉及财经内容。"],
  ].map(([heading = "", text = ""], i) => ({ heading, text, anchor_ids: [String(i)] }));
  expect(readingSummary({ ...report, sections }).sections).toEqual(sections);
});

it("日常正文不能被拿来重复充当空标题，空白历史稿不拼出结论", async () => {
  const user = userEvent.setup();
  const source = {
    ...report,
    title: "本场直播没有涉及任何财经内容",
    brief: { ...report.brief, text: "没有财经内容。" },
    sections: [{ heading: "结论｜无财经内容", text: "今晚八点开门。", anchor_ids: ["a"] }],
  };
  const view = render(<LiveSummary summary={source} />);
  expect(screen.getByRole("article").textContent.match(/今晚八点开门/gu)).toHaveLength(1);
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  expect(await navigator.clipboard.readText()).toBe("整场总结\n\n核心结论\n- 今晚八点开门。");
  view.rerender(
    <LiveSummary
      summary={{
        ...source,
        brief: { ...source.brief, text: "" },
        sections: [{ heading: "无财经内容", text: " ", anchor_ids: ["b"] }],
      }}
    />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("暂无可用总结");
  expect(screen.queryByText(/今晚八点/)).toBeNull();
});

it.each(["不建议追高", "若跌破 30 元则止损", "音频缺失，尾段无法确认", "周六 15 点集合"])(
  "范围套话是唯一正文时，保留标题事实 %s",
  (fact) => {
    const row = {
      heading: "结论｜" + fact,
      text: "本场直播没有涉及任何财经内容。",
      anchor_ids: ["a"],
    };
    const view = summaryHighlights({
      ...report,
      brief: { ...report.brief, text: "" },
      sections: [row],
    });
    expect(view.points).toEqual([fact]);
  },
);

it("旧汇编串接的摘要、直接引用及数字核对占位不进入短总结", () => {
  const raw = "我在这里停一下。";
  const sections = [
    { heading: "开场", text: raw, anchor_ids: ["a"] },
    { heading: "数字", text: "此段含未匹配的数字，请查看下方引用。", anchor_ids: ["a"] },
    { heading: "结论｜走势", text: "短期走势仍有变数。", anchor_ids: ["b"] },
  ];
  const source = {
    ...report,
    title: raw,
    brief: { ...report.brief, text: sections.map((row) => row.text).join(" ") },
    sections,
    citations: [
      {
        anchor_id: "a",
        raw_text: raw,
        text: raw,
        start_ms: 1,
        end_ms: 2,
        precision: "SEGMENT",
        raw_version_id: "v",
        corrected_version_id: null,
      },
    ],
  };
  const view = summaryHighlights(source);
  expect(view.title).not.toContain(raw);
  expect(view.lead).toBe("");
  expect(view.title).toBe("走势");
  expect(view.points).toEqual(["短期走势仍有变数。"]);
});

it("分章标题含原文时仍保留独立且可用的摘要", () => {
  const result = summaryHighlights({ ...report, title: "逐字稿摘录", sections: [] });
  expect(result.title).toBe("整场总结");
  expect(result.lead).toBe(report.brief.text);
});

const unmatched = "此段含未匹配的数字，请查看下方引用。";
const notice = "博主明确相关表述不能作为操作建议。";
function block(heading: string, text: string) {
  return { heading, text, anchor_ids: ["a"] };
}

it.each([32, 42])("汇编首段重复时仍逐章阅读、搜索和复制，原始 %i 节", async (count) => {
  const user = userEvent.setup();
  const item = (i: number) => ({
    heading: i === 0 ? "开场心态" : i === 1 ? "考试直播" : "资金观察" + String(i),
    text:
      i === 0
        ? "开场先说市场情绪。"
        : "第" + String(i) + "项观点，若条件变化则回撤风险仍在。".repeat(3),
    anchor_ids: [String(i)],
  });
  const rows = Array.from({ length: count }, (_, i) => item(i));
  const citations = rows.map((_, i) => ({
    anchor_id: String(i),
    start_ms: i * 100,
    end_ms: i * 100 + 80,
    raw_version_id: "r",
    corrected_version_id: null,
    precision: "segment",
    text: "原话" + String(i),
    raw_text: "原话" + String(i),
  }));
  const source = {
    ...report,
    title: "下播分章汇编",
    partial: true,
    citations,
    brief: { ...item(0), heading: "核心摘要" },
    limitations: ["概览或详述未完成，以下仅按已校验的分章和原文引用汇编。"],
    sections: [
      { ...item(2), heading: "分章补充 · 重复" },
      ...rows,
      block("无效出处", "越界正文"),
      { ...item(2), heading: "逐字稿摘录", text: "摘录正文" },
      { ...item(3), text: "原话3" },
    ],
  };
  const original = structuredClone(source);
  render(<LiveSummary summary={source} />);
  const article = screen.getByRole("article");
  const headings = within(article).getAllByRole("heading", { level: 3 });
  expect(headings).toHaveLength(count);
  expect(article).toHaveTextContent("共 " + String(count) + " 章");
  expect(
    within(article)
      .getByText(/整场总结待补全/)
      .closest("p"),
  ).toHaveClass("bg-accent-soft/65");
  expect(article).not.toHaveTextContent(
    /核心结论|重点专题|主题摘要|越界正文|摘录正文|从心态到考试直播|原话3/,
  );
  for (const [i, heading] of headings.entries()) {
    const tone = i % 2 === 0 ? "primary" : "secondary";
    const badge = within(heading).getByText(String(i + 1).padStart(2, "0"));
    expect(badge).toHaveClass("bg-topic-" + tone);
    expect(heading.closest("section")).toHaveClass("bg-topic-" + tone + "/5");
    expect(heading.closest("section")?.querySelector("li")).toBeInTheDocument();
  }
  const last = "资金观察" + String(count - 1);
  await user.type(screen.getByRole("searchbox"), last);
  expect(article.querySelector("mark")).toHaveTextContent(last);
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const text = await navigator.clipboard.readText();
  expect(text.match(/开场先说市场情绪/g)).toHaveLength(1);
  expect(text).toContain("01　开场心态\n- 开场先说市场情绪。");
  expect(text).toContain(String(count) + "　" + last);
  expect(text).not.toMatch(/原话3|越界正文|摘录正文/);
  await user.click(screen.getByRole("searchbox"));
  await user.paste(String(count) + "　" + last);
  expect(article.querySelector("mark")?.textContent).toBe(String(count) + "　" + last);
  expect(source).toEqual(original);
});

it.each([false, true])(
  "摘要和两项结论数字待核时，独立声明不能挡住正文，部分汇编 %s",
  async (partial) => {
    const user = userEvent.setup();
    const source = {
      ...report,
      partial,
      brief: block("核心摘要", unmatched),
      sections: [
        block("分章补充 · 结束语", "本场可用的逐字稿只留下收尾片段。"),
        block("结论｜起点", unmatched),
        block("结论｜政策", unmatched),
        block("专题｜非操作建议", notice),
        block("开场｜直播开始", "感谢等待。"),
        block("市场｜早盘", "旧章节。"),
        block("市场｜午盘", "相邻旧章节会被自动归入同一主题。"),
        block("逐字稿原文", "这里是原话。"),
        block("详述｜原文｜片段", "另一句原话。"),
        block("详述｜预期｜年度变化", "起点较低，仍需注意波动。"),
        block("详述｜预期｜年度补充", "同主题的补充。"),
        block("详述｜政策｜落地时间", "尚在讨论。若未通过，预期会改变。"),
        block("详述｜结构｜资金变化", "增持力度超过减持。"),
        block("详述｜海外｜指数", "另一话题。"),
      ],
    };
    const original = structuredClone(source);
    render(<LiveSummary summary={source} />);
    const article = screen.getByRole("article");
    expect(article).toHaveTextContent("主题摘要：起点较低，仍需注意波动。");
    expect(
      within(article)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual([
      "预期：年度补充",
      "政策：落地时间",
      "结构：资金变化",
      "另一话题。",
      "同主题的补充。",
      "尚在讨论。",
      "若未通过，预期会改变。",
      "增持力度超过减持。",
    ]);
    expect(article).toHaveTextContent(notice);
    expect(article).not.toHaveTextContent(/非操作建议|开场|原话|收尾|旧章节|待核|未匹配/);
    await user.type(screen.getByRole("searchbox"), "增持");
    expect(article.querySelector("mark")).toHaveTextContent("增持");
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "复制整场总结" }));
    const copy = await navigator.clipboard.readText();
    expect(copy).toContain("核心结论\n- 预期：年度补充\n- 政策：落地时间\n- 结构：资金变化");
    expect(copy).toContain("二、政策\n1. 落地时间\n- 尚在讨论。\n- 若未通过，预期会改变。");
    expect(copy.endsWith(notice)).toBe(true);
    expect(copy).not.toMatch(/原话|旧章节|未匹配/);
    expect(source).toEqual(original);
  },
);

it("独立声明既不能占据摘要，也不能单独充当总结，不吞掉有条件的实际判断", () => {
  const source = {
    ...report,
    title: "非操作建议",
    brief: block("核心摘要", "不构成投资建议。"),
    sections: [block("专题｜声明", notice)],
  };
  const view = render(<LiveSummary summary={source} />);
  expect(screen.getByRole("status")).toHaveTextContent("暂无可用总结");
  const text = "不构成投资建议。若预期没有改善，风险仍然存在。";
  view.rerender(<LiveSummary summary={{ ...source, sections: [block("结论｜风险", text)] }} />);
  expect(screen.getByRole("listitem")).toHaveTextContent(text);
  expect(screen.getByRole("heading", { level: 2 })).not.toHaveTextContent("非操作建议");
});

it("旧稿无可用专题时略过收尾、开场和超长段落，保留短章节及完整条件", () => {
  const source = {
    ...report,
    brief: block("核心摘要", unmatched),
    sections: [
      block("专题｜声明", notice),
      block("分章补充 · 零散片段", "本场可用的逐字稿只留下收尾片段。"),
      block("开场 | 寒暄", "大家好。"),
      block("详述｜市场｜长段", "消息".repeat(190) + "尚未证实。"),
      block("资金", "如果没有增量，仍需观察。"),
    ],
  };
  expect(summaryHighlights(source).points).toEqual(["资金：如果没有增量，仍需观察。"]);
  const full = summaryHighlights({ ...source, brief: block("核心摘要", "甲".repeat(355)) });
  expect(full.notice).toBe("");
  expect(full.points).toEqual([]);
});

it("显式专题同名小节合并，每章最多两段，表述边界不重复附加声明", () => {
  const source = {
    ...report,
    brief: block("摘要", unmatched),
    sections: [
      block("专题｜非操作建议", notice),
      block("详述｜主题甲｜原因", "完整的原因。"),
      block("详述｜主题甲｜条件", "须满足条件。"),
      block("详述｜主题甲｜细节", "更长的过程。"),
      block("详述｜主题乙｜观点", "同一主题内的观点。"),
      block("详述｜主题丙｜市场", "有待确认。"),
      block("详述｜主题丁｜变化", "尚不确定。"),
      block("详述｜主题戊｜观察", "需要持续观察。"),
      block("详述｜主题己｜展望", "还有一些变化。"),
      block("详述｜边界｜不能作为操作建议", "所述内容不能作为操作建议。需要研究。"),
      block("网友反馈｜读者提问", "博主作出回应。"),
    ],
  };
  const view = summaryHighlights(source);
  expect(view.chapters.map((group) => group.heading)).toEqual([
    "一、主题甲",
    "二、主题乙",
    "三、主题丙",
  ]);
  expect(view.chapters[0]?.items.map((item) => item.heading)).toEqual(["1. 条件", "2. 细节"]);
  expect(view.topics).toHaveLength(2);
  expect(view.notes.at(-1)?.heading).toBe("边界");
  expect(view.notice).toBe("");
  expect(view.responses).toEqual([{ heading: "读者提问", text: "博主作出回应。" }]);
});

it("标题、摘要、结论与专题重复时只读和复制一遍，同来源的补充事实仍保留", async () => {
  const user = userEvent.setup();
  const lead = "讨论围绕一个提问展开，博主说明这是在提出一个问题，并非劝别人买入。";
  const source = {
    ...report,
    title: "说明提问立场，不是劝买",
    brief: { heading: "主题摘要", text: lead, anchor_ids: ["a"] },
    sections: [
      {
        heading: "结论｜非劝买说明",
        text: "博主说明所讲内容是在提出一个问题，并非劝别人买入。",
        anchor_ids: ["a"],
      },
      {
        heading: "专题｜问题性质",
        text: "开场问候后，博主以一项提问为例，明确其性质是问题而非劝买。",
        anchor_ids: ["a", "b"],
      },
      { heading: "要点｜补充", text: "另有两项独立观察。", anchor_ids: ["a"] },
    ],
  };
  render(<LiveSummary summary={source} />);
  expect(screen.getByText(lead)).toBeVisible();
  expect(screen.queryByText(/非劝买说明|问题性质|说明提问立场/)).toBeNull();
  await user.click(screen.getByRole("button", { name: "复制整场总结" }));
  const text = await navigator.clipboard.readText();
  expect(text).toContain("另有两项独立观察。");
  expect(text.match(/劝/gu)).toHaveLength(1);
  expect(source.sections).toHaveLength(3);
});

it("同一引用下不同否定、金额、条件和来自别处的重述都不误删", () => {
  const lead = "不看好短期走势，若成交增加，仍需观察，价格为30元。";
  const source = {
    ...report,
    brief: { heading: "主题摘要", text: lead, anchor_ids: ["a"] },
    sections: [
      { heading: "结论｜判断", text: "看好短期走势。", anchor_ids: ["a"] },
      { heading: "结论｜条件", text: "如果成交增加，仍需观察。", anchor_ids: ["a"] },
      { heading: "专题｜报价", text: "价格为30元。", anchor_ids: ["a"] },
      { heading: "专题｜其他", text: "不看好短期走势。", anchor_ids: ["b"] },
    ],
  };
  const view = summaryHighlights(source);
  expect(view.points).toHaveLength(2);
  expect(view.topics).toHaveLength(2);
});

it.each([true, false])(
  "有摘要但结论和专题都被去重时，提升独立详述，保留原段，部分汇编 %s",
  async (partial) => {
    const lead = "本次是提问，并非劝别人买入。";
    const source = {
      ...report,
      partial,
      title: "本次是提问",
      brief: block("主题摘要", lead),
      sections: [
        block("结论｜重复说明", "本次是提问，并非劝别人买入。"),
        block("专题｜重复专题", "本次是提问，并非劝别人买入。"),
        block("要点｜补充", "另有一份会议记录。"),
        block("详述｜公司质量｜先检查经营情况", "需要留意负债，不能仅凭规模判断。"),
        block("详述｜公司质量｜补充材料", "还需检查报表附注。"),
        block("详述｜行业变化｜需求回升仍需确认", "若后续订单不足，仍有波动风险。"),
        block("详述｜资金动向｜新增资金尚未入场", "以月末实际披露为准。"),
      ],
    };
    const original = structuredClone(source);
    const user = userEvent.setup();
    render(<LiveSummary summary={source} />);
    const article = screen.getByRole("article");
    expect(within(article).getByRole("heading", { name: "核心结论" })).toBeVisible();
    expect(within(article).getByRole("heading", { name: "重点专题" })).toBeVisible();
    expect(article).toHaveTextContent("公司质量：先检查经营情况");
    expect(article).toHaveTextContent("01行业变化");
    expect(article).toHaveTextContent("02资金动向");
    expect(article).not.toHaveTextContent(/重复说明|重复专题|2\. 补充材料/);
    expect(article).toHaveTextContent("补充材料");
    expect(within(article).getByRole("heading", { level: 2 })).toHaveTextContent(
      "公司质量、行业变化",
    );
    await user.type(screen.getByRole("searchbox"), "需求回升");
    expect(article.querySelectorAll("mark")).toHaveLength(1);
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "复制整场总结" }));
    const copy = await navigator.clipboard.readText();
    for (const text of [
      lead,
      "先检查经营情况",
      "需求回升仍需确认",
      "新增资金尚未入场",
      ...source.sections.slice(2).map((b) => b.text),
    ]) {
      expect(copy.split(text)).toHaveLength(2);
    }
    expect(source).toEqual(original);
  },
);

it("已有独立概览只补缺栏，数字占位、摘录、重复导语与超额分节不用于补卡片", () => {
  const lead = "原材料供应仍需核对。";
  const sections = [
    block("详述｜未核实｜据称增加到 88%", unmatched),
    block("详述｜逐字稿摘录｜单独看似结论的标题", "逐字稿原文：没有这项说法。"),
    block("详述｜已有｜原材料供应仍需核对", lead),
    block("详述｜供需｜需求情况仍需确认", "产量回暖，但需核实订单。"),
    block("详述｜排产｜产线排期暂不调整", "计划仍按原来的进度执行。"),
    block(
      "详述｜其他｜不应恢复过长段落",
      Array.from({ length: 40 }, (_, i) => `第${i + 1}项仍待核实。`).join(""),
    ),
  ];
  const source = { ...report, brief: block("摘要", lead) };
  const withPoint = summaryHighlights({
    ...source,
    sections: [block("结论｜现状", "目前生产正常。"), ...sections],
  });
  expect(withPoint.points).toEqual(["现状：目前生产正常。"]);
  expect(withPoint.topics.map((t) => t.text)).toEqual(["需求情况仍需确认", "产线排期暂不调整"]);
  const withTopic = summaryHighlights({
    ...source,
    sections: [block("专题｜既有", "已发布的专题。"), ...sections],
  });
  expect(withTopic.points[0]).toBe("供需：需求情况仍需确认");
  expect(withTopic.topics).toEqual([{ heading: "既有", text: "已发布的专题。" }]);
  expect(JSON.stringify([withTopic, withPoint])).not.toMatch(/88%|看似结论|不应恢复/);
});

it.each(["PROCESSING", "WAITING", "FAILED", "CANCELLED"] as const)(
  "新任务 %s 时保留旧稿，按实际任务区分版本",
  (state) => {
    const progress: ApiSchemas["LiveAnalysisProgress"] = {
      audio_bps: 10000,
      transcript_bps: 10000,
      correction_bps: 10000,
      timeline_bps: 10000,
      summary_state: state,
      summary_message: "处理中",
      task_id: "new",
    };
    const page = (task_id: string | null, simulated = false) => (
      <LiveSummary summary={{ ...report, task_id, simulated }} progress={progress} />
    );
    const view = render(page("old"));
    const copy = screen.getByRole("button", { name: "复制整场总结" });
    expect(copy).toHaveTextContent(/^$/);
    expect(copy).toHaveAttribute("title", "复制整场总结 · 仍在阅读旧稿 · " + report.version);
    expect(screen.queryByText(/仍在阅读旧稿|aaaaaaaa/)).toBeNull();
    for (const id of ["new", null]) {
      view.rerender(page(id));
      expect(copy).toHaveAttribute("aria-description", "当前稿 · " + report.version);
      expect(screen.queryByText(/当前稿|aaaaaaaa/)).toBeNull();
    }
    view.rerender(page("old", true));
    expect(copy).not.toHaveAttribute("aria-description");
    expect(copy).toHaveAttribute("title", "复制整场总结");
  },
);

it.each(["围绕书的读者互动", "说明提问立场，不是劝买"])(
  "有多条依据时，用已发布财经原段替换偏题导语，阅读、搜索、复制一致 %s",
  async (title) => {
    const user = userEvent.setup();
    const lead = "博主认为稳市政策可能改善预期，仍取决于实际执行。";
    const limit = "这次提问并非劝别人买入。";
    const source = {
      ...report,
      title,
      brief: block("主题摘要", title + "。"),
      sections: [
        block("结论｜声明", limit),
        block("详述｜开场｜读者", "读者留言买书。"),
        block("详述｜行程｜粉丝", "粉丝索要签名。"),
        block("详述｜问答｜收尾", "读者询问如何退书。"),
        block("详述｜数字｜净流入88亿元", unmatched),
        block("逐字稿原文", "资金面极其紧张。"),
        block("详述｜政策｜稳市措施的适用条件", lead),
        block("详述｜资金｜宽基流入", "据博主转述，宽基ETF净流入12亿元。"),
        block("详述｜风险｜注意资金性质", "如果资金成本较高，回撤会放大压力。"),
      ],
    };
    const original = structuredClone(source);
    render(<LiveSummary summary={source} />);
    const article = screen.getByRole("article");
    expect(within(article).getByRole("heading", { level: 2 })).toHaveTextContent(
      "稳市措施的适用条件",
    );
    expect(article).toHaveTextContent(lead);
    expect(article).not.toHaveTextContent(/退书|签名|88亿元|极其紧张/);
    await user.type(screen.getByRole("searchbox"), "宽基ETF");
    expect(article.querySelectorAll("mark")).toHaveLength(1);
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "复制整场总结" }));
    const copy = await navigator.clipboard.readText();
    for (const text of [lead, limit, "净流入12亿元", "如果资金成本较高，回撤会放大压力。"])
      expect(copy.split(text)).toHaveLength(2);
    expect(source).toEqual(original);
  },
);

it("只有互动或孤立线索不替换标题，市场情绪判断和风险边界不被书籍关键词抹除", () => {
  const title = "读者互动";
  const brief = block("主题摘要", "读者分享签名经历。");
  const rows = [
    block("详述｜互动｜行程", "读者询问签名会的时间。"),
    block("详述｜市场｜观察", "博主认为市场情绪已有变化。"),
    { ...block("详述｜风险｜边界", "不可动用杠杆。"), anchor_ids: [] },
  ];
  expect(summaryHighlights({ ...report, title, brief, sections: rows }).lead).toBe(brief.text);
  const mixed = block("摘要", "博主提到卖书冷清可能反映投资者情绪，不能据此判断底部。");
  const view = summaryHighlights({
    ...report,
    title,
    brief: mixed,
    sections: [
      ...rows,
      block("详述｜资金｜方向", "资金流向仍需确认。"),
      block("详述｜风险｜杠杆", "博主不建议使用杠杆。"),
    ],
  });
  expect(view.lead).toBe(mixed.text);
  expect(view.chapters.map((row) => row.heading)).not.toContain("一、互动");
  expect(view.chapters.flatMap((row) => row.items.map((item) => item.text))).toContain(
    "博主不建议使用杠杆。",
  );
});

it.each([false, true])(
  "下播分章汇编按有效出处选用完整财经段，不以书页或摘录作导语 %s",
  (partial) => {
    const lead = block("市场风险｜提示时点", "他回顾当时提醒市场风险的原因，并强调未必出现回撤。");
    const source = {
      ...report,
      partial,
      title: "下播分章汇编",
      brief: block("核心摘要", "原文摘录：各位好。"),
      citations: [
        {
          anchor_id: "a",
          start_ms: 1,
          end_ms: 200,
          raw_version_id: "r",
          corrected_version_id: null,
          precision: "segment",
          text: "原始材料",
          raw_text: "原始材料",
        },
      ],
      sections: [
        block("分章补充 · 投资意义", "博主翻到第69页。"),
        block("投资意义｜回顾", "他问第69页的投资目的。"),
        block("逐字稿原文", "稳市安排。"),
        block("分章补充 · 其他", "他回顾市场风险并转入出行。"),
        { ...block("无效出处", "资金流入。"), anchor_ids: ["b"] },
        lead,
        block("资金｜来源", "机构投资者可能通过宽基进场，不代表已经买入。"),
        block("声明", "不构成投资建议。"),
      ],
    };
    const view = summaryHighlights(source);
    expect(view.lead).toBe(lead.text);
    expect(view.title).toBe("市场风险");
    expect(view.notice).toBe("不构成投资建议。");
    expect(JSON.stringify(view)).not.toMatch(/69页|稳市安排|资金流入/);
    expect(JSON.stringify(view)).toContain("不代表已经买入");
    expect(readingSummary(source).sections).toHaveLength(source.sections.length);
    expect(summaryHighlights({ ...source, citations: [] }).lead).toBe("");
    expect(summaryHighlights({ ...source, brief: report.brief }).lead).toBe(report.brief.text);
  },
);
