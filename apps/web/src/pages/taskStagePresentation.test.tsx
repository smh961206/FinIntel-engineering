import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";
import type { Task } from "../api/tasks";
import { taskFixture } from "../test/fixtures";
import { TaskReference } from "./TaskReference";
import { taskKindsForFilter, taskSections, taskTitle } from "./taskPresentation";

it("任务引用和分组使用后台返回的业务阶段，区分最终时间轴与下播整场总结", () => {
  expect(taskTitle("live.summary", "live.final_timeline")).toBe("最终时间轴");
  expect(taskTitle("live.summary", "live.summary")).toBe("下播整场总结");
  expect(taskKindsForFilter("live")).toEqual([
    "live_segment.asr",
    "live_segment.correct",
    "transcript.reading_layout",
    "live.topics",
    "live.final_timeline",
    "live.summary",
  ]);
  const finalTimeline: Task = {
    ...taskFixture,
    kind: "live.summary",
    stage: "live.final_timeline",
    content_id: "00000000-0000-4000-8000-000000000333",
    context: {
      content_title: "直播复盘",
      creator_name: "海风",
      platform: null,
      live_session_id: null,
      scope: null,
      result_summary: null,
      simulated: null,
    },
  };
  const summary: Task = {
    ...finalTimeline,
    id: "00000000-0000-4000-8000-000000000102",
    stage: "live.summary",
  };
  expect(taskSections([finalTimeline, summary], true).every((section) => section.id === null)).toBe(
    true,
  );
  render(
    <MemoryRouter>
      <TaskReference
        taskId={finalTimeline.id}
        kind={finalTimeline.kind}
        stage={finalTimeline.stage}
        contentTitle="直播复盘"
        creatorName="海风"
      />
    </MemoryRouter>,
  );
  expect(screen.getByRole("link")).toHaveTextContent("最终时间轴 · 海风");
});
