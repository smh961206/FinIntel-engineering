import { expect, it } from "vitest";
import { taskFixture } from "../test/fixtures";
import { taskGuidance } from "./taskGuidance";
import { taskStatusInfo } from "./taskPresentation";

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
