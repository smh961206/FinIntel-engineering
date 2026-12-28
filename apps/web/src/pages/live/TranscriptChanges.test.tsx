import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { first } from "../../test/liveWorkbench";
import { TranscriptChanges } from "./TranscriptChanges";

const source = {
  ...first,
  corrected_version_id: "confirmed",
  raw_text: "📈增长三成，增长三成",
  text: "📈增长三成，增长两成",
};
const proof: ApiSchemas["TranscriptCorrectionEvidence"] = {
  source: "model",
  edits: [
    {
      start: 8,
      end: 9,
      original: "三",
      replacement: "两",
      reason: "与前文数字不一致",
      kind: "asr",
      attention: true,
    },
  ],
  uncertain_terms: [
    { text: "增长", reason: "上下文不足", candidates: ["涨幅", "增幅"], attention: false },
    { text: "三成", reason: "读音不清", candidates: [], attention: true },
  ],
};
const group = () => screen.getByRole("group", { name: "修改依据" });

it("按 Unicode 码点只标对应原文，差异、原因和候选独立呈现，重点标记只认依据", () => {
  render(
    <TranscriptChanges
      lines={[first, { ...source, id: "corrected", correction_evidence: proof }]}
    />,
  );
  const root = group();
  expect(root).not.toHaveTextContent(first.text);
  expect(root).toHaveTextContent(source.raw_text);
  expect(root).toHaveTextContent("模型校对");
  const marked = root.querySelector("mark");
  expect(marked?.previousSibling?.textContent).toBe("📈增长三成，增长");
  expect(marked).toHaveTextContent("三");
  const edits = within(root).getByRole("list", { name: "修改明细" });
  expect(edits.querySelector("del")).toHaveTextContent("三");
  expect(edits.querySelector("ins")).toHaveTextContent("两");
  expect(edits).toHaveTextContent("与前文数字不一致");
  expect(edits).toHaveTextContent("重点核对");
  const candidates = within(root).getByRole("list", { name: "待核对候选" });
  const [one, two] = within(candidates).getAllByRole("listitem");
  expect(one).toHaveTextContent("候选词 涨幅、增幅");
  expect(one).not.toHaveTextContent("重点核对");
  expect(two).toHaveTextContent("暂无候选词");
  expect(two).toHaveTextContent("重点核对");
  expect(root.querySelector("article, [data-source], button, a")).toBeNull();
});

it("未校对不显示依据，原稿不可用、依据缺失和已核验零修改分别说明", () => {
  const view = render(<TranscriptChanges lines={[{ ...first, corrected_version_id: null }]} />);
  expect(screen.queryByRole("group")).toBeNull();
  view.rerender(
    <TranscriptChanges
      lines={[
        { ...source, raw_text: null },
        { ...source, id: "b", text: source.raw_text },
        {
          ...source,
          id: "c",
          text: "未改",
          raw_text: "未改",
          correction_evidence: { source: "legacy", edits: [], uncertain_terms: [] },
        },
      ]}
    />,
  );
  expect(group()).toHaveTextContent("原稿暂不可用，无法对照");
  expect(group()).toHaveTextContent("暂无可核对的修改依据");
  expect(group()).toHaveTextContent("历史记录");
  expect(screen.getAllByText("本段未修改")).toHaveLength(1);
  expect(group()).not.toHaveTextContent(/已审核|已确认|已通过/);
});

it("模拟结果明确标记，依次显示删除和补标点，不重新排列原始证据", () => {
  const edits: ApiSchemas["TranscriptCorrectionEdit"][] = [
    {
      start: 1,
      end: 2,
      original: "好",
      replacement: "好。",
      kind: "punctuation",
      reason: "句末补标点",
      attention: false,
    },
    {
      start: 0,
      end: 1,
      original: "呃",
      replacement: "",
      kind: "format",
      reason: "去除语气词",
      attention: false,
    },
  ];
  render(
    <TranscriptChanges
      lines={[
        {
          ...source,
          raw_text: "呃好",
          text: "好。",
          correction_evidence: { source: "simulated", edits, uncertain_terms: [] },
        },
      ]}
    />,
  );
  expect(group()).toHaveTextContent("模拟结果");
  expect(group()).toHaveTextContent("删除呃");
  expect(group()).toHaveTextContent("好改为好。");
  expect(edits[0]?.start).toBe(1);
});

it("原文或校对结果变更时不猜测高亮、不沿用旧依据", () => {
  const view = render(<TranscriptChanges lines={[{ ...source, correction_evidence: proof }]} />);
  for (const change of [{ raw_text: "三" + source.raw_text }, { text: source.text + "。" }]) {
    view.rerender(
      <TranscriptChanges lines={[{ ...source, ...change, correction_evidence: proof }]} />,
    );
    expect(group()).toHaveTextContent("暂无可核对的修改依据");
    expect(group().querySelector("mark,del,ins")).toBeNull();
    expect(group()).not.toHaveTextContent("本段未修改");
  }
});

it("空区间插入和来源不符的历史明细即使能重放也不能认领为依据", () => {
  const invalid = {
    ...source,
    raw_text: "甲",
    text: "甲。",
    correction_evidence: {
      ...proof,
      edits: [
        {
          start: 1,
          end: 1,
          original: "",
          replacement: "。",
          kind: "punctuation" as const,
          reason: "缺少对应原文",
          attention: false,
        },
      ],
    },
  };
  const legacy = {
    ...source,
    id: "legacy",
    correction_evidence: { ...proof, source: "legacy" as const },
  };
  render(<TranscriptChanges lines={[invalid, legacy]} />);
  expect(screen.getAllByText("暂无可核对的修改依据")).toHaveLength(2);
  expect(screen.queryByRole("list", { name: "修改明细" })).toBeNull();
  expect(screen.queryByRole("list", { name: "待核对候选" })).toBeNull();
});
