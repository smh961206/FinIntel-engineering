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
): ApiSchemas["TimelineEntry"] => ({
  entry_key,
  position: 0,
  heading,
  summary: "",
  state: "CLOSED",
  part_no: 1,
  start_ms,
  end_ms,
  anchor_ids: [],
});

it("主题起点显示节点，悬停落在主题区间内时固定显示节点时间和标题，录像缺口优先", () => {
  const topics = [
    topic("opening", 10_000, 20_000, "开场"),
    topic("chapter", 36_000, 40_000, "黑寡妇的坚守"),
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
  expect(screen.getByRole("tooltip")).toHaveTextContent("00:00:36 黑寡妇的坚守");
  expect(view.container.querySelector("[data-topic-node='chapter']")).toHaveClass("scale-125");

  hover(39_500);
  expect(screen.getByRole("tooltip")).toHaveTextContent("00:00:36 黑寡妇的坚守");
  hover(25_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent("00:00:25");
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("开场");

  hover(50_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent("录像缺口 · 00:00:49 – 00:00:51");
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("缺口内主题");
  fireEvent.pointerLeave(rail);
  expect(screen.queryByRole("tooltip")).toBeNull();
});
