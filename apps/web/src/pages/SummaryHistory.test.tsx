import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { CompareHistory } from "./SummaryHistory";
import { summaryStage, splitLegacySummary } from "./summaryStages";

it("按阶段修改旧模板，保留公共规则与其他阶段", () => {
  const body =
    "专题版 v1.2.2\n- 综述：主线\n- 补充：问答\n- 详述：正文\n- 未提供 edition 时分章\n只输出符合 report 的结果";
  const staged = splitLegacySummary(body);
  if (!staged) throw new Error("模板转换失败");
  const changed = summaryStage(staged, "详述")?.replace("扩展原因和条件");
  if (!changed) throw new Error("详述修改失败");
  expect(changed).toBe(staged.replace("- 详述：正文", "扩展原因和条件"));
  expect(summaryStage(changed, "补充")?.text).toBe("- 补充：问答");
  expect(summaryStage(changed, "全文")).toBeNull();
  expect(splitLegacySummary(changed)).toBeNull();
});

it("只允许同稿不同版本，并显示精简差异和分阶段结果", async () => {
  const user = userEvent.setup();
  const first = {
    revision: 4,
    prompt_revision: 6,
    version_id: "a",
    sample_hash: "same",
    model: "flash",
    compact: true,
    title: "真实标题",
    brief: "主题摘要",
    sections: [
      {
        phase: "详述",
        heading: "经历｜首次售书",
        text: "首本书售出",
        references: 2,
        timeline_copy: false,
      },
    ],
  };
  render(
    <CompareHistory
      items={[
        first,
        { ...first, revision: 3, prompt_revision: 5, version_id: "b", compact: false },
        { ...first, revision: 2, prompt_revision: 4, version_id: "c", sample_hash: "changed" },
      ]}
    />,
  );
  expect(screen.getByLabelText("对照版本").querySelectorAll("option")).toHaveLength(1);
  expect(screen.getByText(/差异不能完全/)).toBeVisible();
  expect(screen.getAllByText("首本书售出")).toHaveLength(2);
  await user.click(screen.getByRole("button", { name: "综述" }));
  expect(screen.getAllByText("真实标题")).toHaveLength(2);
  expect(screen.queryByText("首本书售出")).toBeNull();
});
