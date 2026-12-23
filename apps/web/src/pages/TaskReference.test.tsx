import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it } from "vitest";

import { TaskReference } from "./TaskReference";

const taskId = "00000000-0000-4000-8000-000000000101";

function show(contentTitle: string | null, creatorName: string | null, kind = "live_segment.asr") {
  return render(
    <MemoryRouter>
      <TaskReference
        taskId={taskId}
        kind={kind}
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

it("提示词 A/B 评测以任务类型为主，直播标题和博主仅标为评测样本", () => {
  show("盘后复盘", "测试博主", "prompt.test.correction");
  const link = screen.getByRole("link");
  expect(Array.from(link.children).map((element) => element.textContent)).toEqual([
    "逐字稿校对 A/B 评测",
    "评测样本：测试博主 · 盘后复盘",
    "#00000000",
  ]);
  expect(link).toHaveAttribute(
    "title",
    `逐字稿校对 A/B 评测 · 评测样本：测试博主 · 盘后复盘 · ${taskId}`,
  );
  expect(link).toHaveAttribute("href", "/tasks/" + taskId);
});

it("手工提示词回放不虚构直播标题或所属博主", () => {
  show(null, null, "prompt.test");
  const link = screen.getByRole("link");
  expect(Array.from(link.children).map((element) => element.textContent)).toEqual([
    "提示词样本回放",
    "手工样本 · 未关联直播",
    "#00000000",
  ]);
});
