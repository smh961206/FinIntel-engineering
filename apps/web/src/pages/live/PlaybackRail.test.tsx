import { createRef } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { PlaybackRail } from "./PlaybackRail";

const topic = (
  entry_key: string,
  start_ms: number | null,
  end_ms: number | null,
  heading: string,
  summary = "",
): ApiSchemas["TimelineEntry"] => ({
  entry_key,
  position: 0,
  heading,
  summary,
  state: "CLOSED",
  part_no: 1,
  start_ms,
  end_ms,
  anchor_ids: [],
});

it("主题起点显示分段刻度，悬停展示指针时间与小标题并高亮到下一节点的区间，缺口优先", () => {
  const topics = [
    topic("opening", 10_000, 20_000, "开场", "先交代本场背景与讨论范围。"),
    topic("chapter", 36_000, 40_000, "黑寡妇的坚守", "围绕持仓逻辑与风险边界展开。"),
    topic("open", null, null, "未定时主题"),
    topic("invalid", 45_000, 40_000, "无效区间"),
    topic("during-gap", 50_000, 55_000, "缺口内主题"),
  ];
  const view = render(
    <PlaybackRail
      ref={createRef<HTMLInputElement>()}
      topics={topics}
      items={[
        { kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 49_000 },
        { kind: "GAP", segment_id: null, start_ms: 49_000, end_ms: 51_000 },
        { kind: "VIDEO", segment_id: "b", start_ms: 51_000, end_ms: 60_000 },
      ]}
      end={60_000}
      position={0}
      live={false}
      seek={vi.fn()}
    />,
  );
  const rail = view.container.firstElementChild as HTMLDivElement;
  vi.spyOn(rail, "getBoundingClientRect").mockReturnValue({
    x: 0,
    y: 0,
    left: 0,
    top: 0,
    right: 614,
    bottom: 28,
    width: 614,
    height: 28,
    toJSON: () => ({}),
  });
  const hover = (ms: number) => fireEvent.pointerMove(rail, { clientX: 7 + (600 * ms) / 60_000 });

  expect(view.container.querySelectorAll("[data-topic-node]")).toHaveLength(2);
  hover(37_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent("00:00:37 黑寡妇的坚守");
  expect(screen.getByRole("tooltip")).toHaveStyle({ left: "61.66666666666667%" });
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("围绕持仓逻辑");
  expect(view.container.querySelector("[data-topic-node='chapter']")).toHaveClass(
    "top-1/2",
    "h-3",
    "w-1",
    "bg-sky-200",
  );
  expect(view.container.querySelector("[data-topic-range='chapter']")).toHaveStyle({
    left: "60%",
    width: "40%",
  });

  hover(39_500);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/^00:00:39 黑寡妇的坚守$/);
  hover(25_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent("00:00:25 开场");
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("先交代本场背景");
  expect(view.container.querySelector("[data-topic-range='opening']")).toHaveStyle({
    left: "16.666666666666664%",
    width: "43.33333333333333%",
  });
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("黑寡妇的坚守");

  hover(47_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/^00:00:47 黑寡妇的坚守$/);

  hover(50_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent("录像缺口 · 00:00:49 – 00:00:51");
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("缺口内主题");
  expect(view.container.querySelector("[data-topic-range]")).toBeNull();
  hover(56_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/^00:00:56 黑寡妇的坚守$/);
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("围绕持仓逻辑");
  hover(60_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/^00:01:00$/);
  expect(view.container.querySelector("[data-topic-range]")).toBeNull();
  fireEvent.pointerLeave(rail);
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("长场次按最多三分钟的间隔收敛轨道刻度，完整主题仍可悬停定位", () => {
  const topics = Array.from({ length: 31 }, (_, index) =>
    topic(`topic-${index}`, index * 60_000, index * 60_000 + 50_000, `主题 ${index}`),
  );
  const view = render(
    <PlaybackRail
      ref={createRef<HTMLInputElement>()}
      topics={topics}
      items={[{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 1_800_000 }]}
      end={1_800_000}
      position={0}
      live={false}
      seek={vi.fn()}
    />,
  );
  const rail = view.container.firstElementChild as HTMLDivElement;
  vi.spyOn(rail, "getBoundingClientRect").mockReturnValue({
    x: 0,
    y: 0,
    left: 0,
    top: 0,
    right: 614,
    bottom: 28,
    width: 614,
    height: 28,
    toJSON: () => ({}),
  });
  const nodes = [...view.container.querySelectorAll("[data-topic-node]")];
  expect(nodes).toHaveLength(10);
  expect(nodes.at(-1)).toHaveAttribute("data-topic-node", "topic-27");
  fireEvent.pointerMove(rail, { clientX: 7 + (600 * 65_000) / 1_800_000 });
  expect(screen.getByRole("tooltip")).toHaveTextContent("00:01:05 主题 1");
});
