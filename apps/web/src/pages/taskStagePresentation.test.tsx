import { expect, it } from "vitest";
import { taskKindGroups, taskKinds, taskKindsForFilter, taskTitle } from "./taskPresentation";

it("任务类型筛选不提供模拟任务分组，仍保留模拟任务的显示名称", () => {
  expect(taskKindGroups.map((group) => group.id)).toEqual(["live", "prompt", "support"]);
  const filteredKinds = taskKindGroups.flatMap((group) => [...group.kinds]);
  expect(filteredKinds).not.toContain("runtime.fake");
  expect(filteredKinds).not.toContain("ai.fake");
  expect(taskKinds["runtime.fake"]).toBe("运行时模拟任务");
  expect(taskKinds["ai.fake"]).toBe("AI 模拟任务");
});

it("任务分组保留下播总结并移除已停用的最终时间轴", () => {
  expect(taskTitle("live.summary", "live.summary")).toBe("下播整场总结");
  expect(taskKindsForFilter("live")).toEqual([
    "live_segment.asr",
    "live_segment.correct",
    "transcript.reading_layout",
    "live.topics",
    "live.summary",
  ]);
  expect(taskKinds["live.partial_report"]).toBe("阶段报告");
  expect(taskKindsForFilter("support")).toEqual([
    "live_segment.classify_entities",
    "live.partial_report",
    "live.partial_report.index",
  ]);
});
