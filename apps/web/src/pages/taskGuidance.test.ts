import { expect, it } from "vitest";
import type { Task } from "../api/tasks";
import { taskFixture } from "../test/fixtures";
import { taskGuidance } from "./taskGuidance";
import { taskStatusInfo } from "./taskPresentation";

function failedTask(kind: string, reason: string): Task {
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

it("覆盖缺口导致的 PARTIAL_SUCCESS 表示处理完成，不是执行失败", () => {
  const task = {
    ...taskFixture,
    kind: "live.summary",
    stage: "live.summary",
    state: "PARTIAL_SUCCESS" as const,
    outcome: {
      execution_state: "SUCCEEDED" as const,
      coverage_state: "PARTIAL" as const,
      coverage_gaps: [{ reason: "MEDIA_DISCONTINUITY", start_ms: 129112, end_ms: 135559 }],
    },
  };

  expect(taskStatusInfo(task)).toMatchObject({
    failed: false,
    title: "处理已完成，内容部分覆盖",
  });
  expect(taskGuidance(task)).toBeNull();
});

it("本地汇编部分完成可与材料完整并存，正常成功也不显示覆盖缺口", () => {
  const task: Task = {
    ...taskFixture,
    kind: "live.summary",
    stage: "live.summary",
    state: "PARTIAL_SUCCESS",
    outcome: { execution_state: "SUCCEEDED", coverage_state: "COMPLETE", coverage_gaps: [] },
  };
  expect(taskStatusInfo(task)).toMatchObject({
    failed: false,
    partialResult: true,
    partialCoverage: false,
    title: "任务仅部分完成",
  });
  expect(taskStatusInfo({ ...task, state: "SUCCESS" })).toMatchObject({
    failed: false,
    partialResult: false,
    partialCoverage: false,
  });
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
    reason: "输入已更新，本任务已被新版本替代。",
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
