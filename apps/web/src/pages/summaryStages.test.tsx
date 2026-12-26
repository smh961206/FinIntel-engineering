import { expect, it } from "vitest";
import { chapterReplay, summaryStage, splitLegacySummary } from "./summaryStages";

it("按阶段修改旧模板，保留公共规则与其他阶段", () => {
  const body =
    "专题版 v1.2.2\n- 综述：主线\n- 补充：问答\n- 详述：正文\n- 未提供 edition 时分章\n只输出符合 report 的结果";
  const staged = splitLegacySummary(body);
  if (!staged) throw new Error("模板转换失败");
  expect(summaryStage(staged, "分章")?.text).toBe("- 未提供 edition 时分章");
  const changed = summaryStage(staged, "详述")?.replace("扩展原因和条件");
  if (!changed) throw new Error("详述修改失败");
  expect(changed).toBe(staged.replace("- 详述：正文", "扩展原因和条件"));
  expect(summaryStage(changed, "补充")?.text).toBe("- 补充：问答");
  expect(summaryStage(changed, "全文")).toBeNull();
  expect(splitLegacySummary(changed)).toBeNull();
});

it("分章回放仅识别有效原始材料，不往样本写入虚构的 edition", () => {
  const timeline = [{ heading: "经营", anchor_refs: ["s1"] }];
  const payload = { timeline, content_meta: { anchor_coverage: "all-v1" } };
  expect(chapterReplay(payload)).toBe("分章分页");
  expect(chapterReplay({ timeline: [{ heading: "最终逐字稿窗口", anchor_refs: ["a1"] }] })).toBe(
    "分章分页",
  );
  expect(chapterReplay({ timeline })).toBe("中间归并");
  expect(chapterReplay({ ...payload, edition: "分章分页" })).toBe("");
  expect(chapterReplay({ ...payload, edition: "概览" })).toBe("");
  expect(chapterReplay({ timeline: [] })).toBe("");
  expect(chapterReplay({ timeline: [null] })).toBe("");
  expect(payload).not.toHaveProperty("edition");
});
