import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import type { ApiSchemas } from "../api/client";
import { TaskReviewResult } from "./TaskReviewResult";

const side = {
  valid: false,
  output: null,
  reason: "基线未获得可比输出",
  elapsed_ms: 12,
  model: "fixture",
  agent_run_id: null,
  input_tokens: null,
  output_tokens: null,
  cost_cny: null,
  cost_unknown: false,
};
const review = {
  mode: "provider",
  task_code: "PT-010",
  sample_version_ids: [],
  safe_to_review: false,
  baseline: side,
  candidate: { ...side, elapsed_ms: 0, reason: "基线未获得可比输出，候选模型未调用" },
} satisfies ApiSchemas["PromptReviewResult"];

it("旧评测明确未调用时不把候选侧判为校验失败，也不显示虚构耗时", () => {
  render(<TaskReviewResult review={review} completed={false} />);
  expect(screen.getByText("A/B 评测尚未完成")).toBeVisible();
  expect(screen.getByText(review.candidate.reason)).toBeVisible();
  const candidate = within(screen.getByRole("region", { name: "候选 B" }));
  expect(candidate.getByText("未调用")).toBeVisible();
  expect(candidate.queryByText(/校验失败|0 毫秒/)).toBeNull();
});

it.each([true, false])("候选已调用但无正文，未知费用=%s，区分待对账与实际拒答", (unknown) => {
  const baseline = { ...side, valid: true, output: { text: "结果" }, reason: null };
  const candidate = {
    ...side,
    agent_run_id: "00000000-0000-4000-8000-000000000721",
    cost_unknown: unknown,
    cost_cny: unknown ? null : "0.01",
    reason: unknown ? "外部结果未知" : "候选模型拒答",
  };
  render(<TaskReviewResult review={{ ...review, baseline, candidate }} completed={!unknown} />);
  const card = within(screen.getByRole("region", { name: "候选 B" }));
  expect(card.queryByText("未调用")).toBeNull();
  expect(card.getByText(unknown ? "待对账" : "校验失败")).toBeVisible();
  expect(screen.getByText(unknown ? "A/B 评测尚未完成" : "A/B 评测未通过")).toBeVisible();
});
