import { expect, it } from "vitest";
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
