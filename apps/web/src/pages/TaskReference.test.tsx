import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";

import { TaskReference } from "./TaskReference";

const taskId = "00000000-0000-4000-8000-000000000101";

function show(contentTitle: string | null, creatorName: string | null) {
  return render(
    <MemoryRouter>
      <TaskReference
        taskId={taskId}
        kind="live_segment.asr"
        contentTitle={contentTitle}
        creatorName={creatorName}
      />
    </MemoryRouter>,
  );
}

it("任务引用首行只显示内容标题，次行显示类型和主播，并附短编号", () => {
  show("盘后复盘", "测试博主");
  const link = screen.getByRole("link");
  expect(Array.from(link.children).map((element) => element.textContent)).toEqual([
    "盘后复盘",
    "直播转写 · 测试博主",
    "#00000000",
  ]);
  expect(link).toHaveAttribute("title", `盘后复盘 · 直播转写 · 测试博主 · ${taskId}`);
});

it("缺少内容标题时首行回退为任务类型，仍先显示类型相关信息和主播", () => {
  show(null, "测试博主");
  const link = screen.getByRole("link");
  expect(Array.from(link.children).map((element) => element.textContent)).toEqual([
    "直播转写",
    "测试博主",
    "#00000000",
  ]);
});
