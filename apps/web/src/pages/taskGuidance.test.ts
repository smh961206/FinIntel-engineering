import { expect, it } from "vitest";
import type { Task } from "../api/tasks";
import { taskFixture } from "../test/fixtures";
import { taskDisplayState, taskGuidance } from "./taskGuidance";
import { taskScopeLabel, taskStatusInfo } from "./taskPresentation";

function failedTask(
  kind: string,
  reason: string,
): Task & { context: NonNullable<Task["context"]> } {
  return {
    ...taskFixture,
    kind,
    content_id: "00000000-0000-4000-8000-000000000702",
    state: "FAILED",
    reason,
    context: {
      bills: [],
      content_title: "测试直播",
      creator_name: "测试博主",
      live_session_id: "00000000-0000-4000-8000-000000000701",
      platform: "douyin",
      scope: null,
      sequence: null,
      playback_start_ms: null,
      result_summary: null,
      result_preview: null,
      result_detail: null,
      simulated: false,
    },
  };
}

it("旧版异常分类仅用于诊断，直播不可见时不引导手动重做", () => {
  const task = failedTask("live.summary", "INVALID_ANALYSIS");
  task.context.exception_status = "REPROCESS";
  task.context.live_session_id = null;
  expect(taskGuidance(task)).toEqual({
    advice: "直播记录不可见。可在任务详情核对来源、已有结果和用量。",
  });
});

it.each([
  ["transcript.reading_layout", "READING_LAYOUT_FAILED", "语义分段未取得可用结果"],
  ["transcript.reading_layout", "READING_LAYOUT_INVALID", "分段结果未通过校验"],
  ["transcript.reading_layout", "READING_LAYOUT_INPUT_INVALID", "分段输入已失效或场次未授权"],
  ["live.summary", "INVALID_ANALYSIS", "分析输入或引用未通过校验"],
  ["live.topics", "INVALID_ANALYSIS", "分析输入或引用未通过校验"],
])("%s 的 %s 保留中文说明并回查本场，费用未确定时优先对账", (kind, reason, label) => {
  const task = failedTask(kind, reason);
  expect(taskStatusInfo(task).reason).toBe(label);
  expect(taskGuidance(task, reason)?.destination).toBe("直播详情");
  expect(taskGuidance(task, "UNKNOWN_EXTERNAL_EFFECT")?.destination).toBe("用量与费用");
});

it("分段输入更新时说明旧任务被拦截，并引导核对自动生成的新任务", () => {
  const guidance = taskGuidance({
    ...taskFixture,
    kind: "transcript.reading_layout",
    content_id: "00000000-0000-4000-8000-000000000702",
    state: "FAILED",
    reason: "READING_LAYOUT_STALE",
    context: {
      bills: [],
      content_title: "测试直播",
      creator_name: "测试博主",
      live_session_id: "00000000-0000-4000-8000-000000000701",
      platform: "douyin",
      scope: null,
      sequence: null,
      playback_start_ms: null,
      result_summary: null,
      result_preview: null,
      result_detail: null,
      simulated: false,
    },
  });

  expect(guidance).toEqual({
    advice:
      "逐字稿在任务执行前已更新，旧版本已被拦截且未调用模型。请稍后核对是否已按最新版本生成分段任务，无需补传音频或手工重试。 可在直播详情核对处理进度和缺口。",
    destination: "直播详情",
  });
});

const version = "00000000-0000-4000-8000-000000000912";
const published = {
  ...failedTask("live.summary", "PARTIAL_SUCCESS"),
  state: "PARTIAL_SUCCESS" as const,
  result_version_ids: [version],
  context: {
    ...failedTask("live.summary", "").context,
    result_preview: "已发布的报告",
    result_detail: { version_id: version, text: "已发布的报告", source_text: null, edits: null },
  },
  outcome: {
    execution_state: "SUCCEEDED" as const,
    coverage_state: "PARTIAL" as const,
    coverage_gaps: [{ reason: "MEDIA_DISCONTINUITY", start_ms: 129112, end_ms: 135559 }],
  },
};

it.each(["douyin", "bilibili"] as const)(
  "%s 已发布的旧报告在列表和详情中均已完成，保留材料诊断",
  (platform) => {
    const context = { ...published.context, platform };
    for (const result_detail of [context.result_detail, null]) {
      const cached = { ...published, context: { ...context, result_detail } };
      expect(taskDisplayState(cached)).toBe("PARTIAL_SUCCESS");
      const task = { ...cached, state: "SUCCESS" as const };
      expect(taskStatusInfo(task)).toMatchObject({
        failed: false,
        completed: true,
        partialCoverage: true,
        reason: null,
        title: "材料覆盖说明",
      });
      expect(taskGuidance(task)).toBeNull();
      expect(taskGuidance(task, "ASR_USAGE_UNKNOWN")?.destination).toBe("用量与费用");
    }
  },
);

it("旧接口不能仅凭覆盖信息、预览或进度判为已交付", () => {
  expect(taskDisplayState({ ...published, progress: 1, result_version_ids: [] })).toBe(
    "PARTIAL_SUCCESS",
  );
  expect(taskDisplayState({ ...published, result_version_ids: [taskFixture.id] })).toBe(
    "PARTIAL_SUCCESS",
  );
  expect(taskDisplayState({ ...published, state: "RUNNING" })).toBe("RUNNING");
  expect(taskDisplayState({ ...published, reason: "PUBLICATION_FAILED" })).toBe("UNDELIVERED");
  expect(taskDisplayState({ ...published, missing_inputs: ["缺第 4 页"] })).toBe("UNDELIVERED");
  expect(taskDisplayState({ ...published, reason: "UNKNOWN_EXTERNAL_RESULT" })).toBe("RECONCILE");
});

it("服务端核验的空识别、补救完成不重复提示历史错误，未核验的旧空结果不推断成功", () => {
  for (const kind of ["live_segment.asr", "live.summary"]) {
    const task = {
      ...taskFixture,
      kind,
      reason: "SUMMARY_CITATIONS_MISSING",
      state: "SUCCESS" as const,
    };
    expect(taskStatusInfo(task)).toMatchObject({ completed: true, reason: null, failed: false });
    expect(taskGuidance(task)).toBeNull();
    expect(taskStatusInfo({ ...task, state: "PARTIAL_SUCCESS" }).completed).toBe(false);
  }
});

it("输入更新导致的自动取消显示中文原因，不暴露内部状态码", () => {
  const task: Task = {
    ...taskFixture,
    kind: "live.topics",
    state: "CANCELLED",
    reason: "input_superseded",
  };
  expect(taskStatusInfo(task)).toMatchObject({
    title: "任务已取消，已有执行记录仍可查看。",
    reason: "输入已更新，旧任务已停止执行。",
  });
  expect(JSON.stringify(taskStatusInfo(task))).not.toContain("input_superseded");
});

it.each([
  "live_segment.correct",
  "transcript.reading_layout",
  "live.topics",
  "live.summary",
  "live.partial_report",
])("提示词驱动任务 %s 的未识别失败进入提示词工程", (kind) => {
  expect(taskGuidance(failedTask(kind, "UNRECORDED_PROMPT_FAILURE"))).toEqual({
    advice: "请查看执行记录，核对任务编号和错误码。",
    destination: "提示词工程",
  });
});

it("总结已生成但发布校验失败时回到直播详情核对，不误导到提示词工程", () => {
  expect(taskGuidance(failedTask("live.summary", "PUBLICATION_FAILED"))).toMatchObject({
    advice:
      "总结已生成，但输入版本、引用或发布校验未通过；请核对处理结果和发布记录。 可在直播详情核对处理进度和缺口。",
    destination: "直播详情",
  });
});

it("直播转写未识别失败回到直播详情，供应商配置失败进入外部服务", () => {
  expect(taskGuidance(failedTask("live_segment.asr", "UNRECORDED_ASR_FAILURE"))?.destination).toBe(
    "直播详情",
  );
  expect(taskGuidance(failedTask("live.summary", "PROVIDER_NOT_FOUND"))?.destination).toBe(
    "外部服务",
  );
});

it("原失败保留诊断，已恢复不再提示修复，未知费用仍需核对", () => {
  const task = failedTask("live.summary", "SUMMARY_CITATIONS_MISSING");
  expect(taskGuidance(task)).toEqual({
    advice: "请核对后续分章是否已用原文摘录补全。 可在直播详情核对处理进度和缺口。",
    destination: "直播详情",
  });
  task.context.scope = "整场 · 历史失败，已恢复";
  expect(taskDisplayState(task)).toBe("RECOVERED");
  expect(taskStatusInfo(task)).toMatchObject({
    completed: false,
    failed: false,
    title: "历史失败已恢复",
  });
  expect(taskGuidance(task)).toBeNull();
  expect(taskDisplayState(task, "UNKNOWN_EXTERNAL_EFFECT")).toBe("RECONCILE");
  task.context.scope = "整场 · 历史失败，已恢复 · 材料覆盖不完整";
  expect(taskDisplayState(task)).toBe("RECOVERED");
  expect(taskGuidance(task)).toBeNull();
  expect(taskDisplayState({ ...task, state: "PARTIAL_SUCCESS" })).toBe("PARTIAL_SUCCESS");
  task.context.scope = "历史失败，已恢复待确认";
  expect(taskDisplayState(task)).toBe("FAILED");
});

it("缓存里的模拟输入缺失不能冒充已交付，也不改写普通业务范围", () => {
  const task = failedTask("runtime.fake", "PARTIAL_SUCCESS");
  task.state = "PARTIAL_SUCCESS";
  task.context.scope = "模拟场景 · 部分完成";
  task.missing_inputs = ["synthetic_optional_input"];
  expect(taskScopeLabel(task)).toBe("模拟场景 · 输入缺失");
  expect(taskDisplayState(task)).toBe("UNDELIVERED");
  expect(taskScopeLabel({ ...task, kind: "live.summary" })).toBe(task.context.scope);
});

it("自动取消要有服务端核验的后继，人工取消和未知费用不能转为已替代", () => {
  const prior = failedTask("live.topics", "input_superseded");
  const task: Task = {
    ...prior,
    state: "CANCELLED",
    context: { ...prior.context, replacement_task_id: "31af97dc-067a-48c7-ae25-6e6b96df01ad" },
  };
  expect(taskDisplayState(task)).toBe("REPLACED");
  expect(taskStatusInfo(task).title).toContain("新任务已交付");
  expect(taskDisplayState({ ...task, context: prior.context })).toBe("CANCELLED");
  expect(taskDisplayState({ ...task, reason: "cancel_requested" })).toBe("CANCELLED");
  expect(
    taskDisplayState({ ...task, context: { ...prior.context, replacement_task_id: task.id } }),
  ).toBe("CANCELLED");
  expect(
    taskDisplayState({
      ...task,
      state: "FAILED",
      context: { ...prior.context, historical_state: "RECONCILING" },
    }),
  ).toBe("RECONCILE");
});

it("待核对的外部响应与已结费用分开说明", () => {
  const task = failedTask("live.summary", "PUBLICATION_FAILED");
  task.context.historical_state = "RECONCILING";
  task.context.bills = [
    {
      amount: "0.02",
      currency: "CNY",
      tokens: 100,
      audio_seconds: null,
      estimated: false,
      pending: false,
      unknown: false,
    },
  ];
  expect(taskGuidance(task)?.advice).toContain("已登记账单有结算金额");
  task.context.bills = task.context.bills.map((bill) => ({ ...bill, unknown: true }));
  expect(taskGuidance(task)?.advice).not.toContain("已登记账单有结算金额");
});

it("归档和来源缺失保留原始失败，外部结果待核优先", () => {
  const t = failedTask("live_segment.asr", "ASR_FAILED");
  t.context.exception_status = "SOURCE_LOST";
  expect(taskDisplayState(t)).toBe("SOURCE_LOST");
  t.context.archived = true;
  expect(taskDisplayState(t)).toBe("ARCHIVED");
  expect(t.state).toBe("FAILED");
  t.context.historical_state = "RECONCILING";
  t.context.exception_status = "DELIVERED_PENDING";
  expect(taskDisplayState(t)).toBe("RECONCILE");
  expect(taskStatusInfo(t).title).toContain("后续任务已交付");
});

it.each([
  ["BILLING", "费用待核", "有费用尚未结清"],
  ["DELIVERED", "后续任务已交付", "无需重做"],
  ["DELIVERY", "交付待核", "旧稿不能证明"],
  ["OTHER", "其他待核", "原调用"],
] as const)("待核分类 %s 优先于旧归档及补交标记", (kind, title, advice) => {
  const t = failedTask("live.summary", "ANALYSIS_FAILED");
  t.context.historical_state = "RECONCILING";
  t.context.reconciliation_kind = kind;
  t.context.archived = true;
  t.context.exception_status = "DELIVERED_PENDING";
  expect(taskDisplayState(t)).toBe(kind + "_PENDING");
  expect(taskStatusInfo(t).title).toContain(title);
  expect(taskGuidance(t)?.advice).toContain(advice);
  expect(taskGuidance(t)?.advice).toContain("请勿重复提交");
});

it("人工结案不冒充成功，费用异常重新提示", () => {
  const t = failedTask("prompt.test.reading", "PROMPT_REVIEW_UNKNOWN_USAGE");
  t.context.historical_state = "RECONCILING";
  t.context.reconciliation_kind = "CLOSED";
  expect(taskDisplayState(t)).toBe("MANUALLY_CLOSED");
  expect(taskGuidance(t)).toBeNull();
  expect(taskStatusInfo(t).impact).toContain("上限估算");
  t.context.bills = [
    {
      amount: null,
      currency: "CNY",
      tokens: null,
      audio_seconds: null,
      estimated: false,
      pending: true,
      unknown: true,
    },
  ];
  expect(taskDisplayState(t)).toBe("BILLING_PENDING");
  expect(taskGuidance(t)?.destination).toBe("用量与费用");
});
