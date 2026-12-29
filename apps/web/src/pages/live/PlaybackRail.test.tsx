import { createRef } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { PlaybackRail } from "./PlaybackRail";
import { railTopicLabel } from "./playbackTopicLabel";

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
  expect(screen.getByRole("tooltip")).toHaveTextContent(/^预览 00:00:39 黑寡妇的坚守$/);
  hover(25_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent("00:00:25 开场");
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("先交代本场背景");
  expect(view.container.querySelector("[data-topic-range='opening']")).toHaveStyle({
    left: "16.666666666666664%",
    width: "43.33333333333333%",
  });
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("黑寡妇的坚守");

  hover(47_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/^预览 00:00:47 黑寡妇的坚守$/);

  hover(50_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent("录像缺口 · 00:00:49 – 00:00:51");
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("缺口内主题");
  expect(view.container.querySelector("[data-topic-range]")).toBeNull();
  hover(56_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/^预览 00:00:56 黑寡妇的坚守$/);
  expect(screen.getByRole("tooltip")).not.toHaveTextContent("围绕持仓逻辑");
  hover(60_000);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/^预览 00:01:00$/);
  expect(view.container.querySelector("[data-topic-range]")).toBeNull();
  fireEvent.pointerLeave(rail);
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("非零播放原点只影响坐标，缺口和主题长度保持比例，极窄缺口不遮挡恢复点", () => {
  const view = render(
    <PlaybackRail
      ref={createRef<HTMLInputElement>()}
      topics={[topic("restored", 60000, 90000, "恢复后的主题")]}
      items={[
        { kind: "VIDEO", segment_id: "a", start_ms: 30000, end_ms: 59900 },
        { kind: "GAP", segment_id: null, start_ms: 59900, end_ms: 60000 },
        { kind: "VIDEO", segment_id: "b", start_ms: 60000, end_ms: 90000 },
      ]}
      end={90000}
      origin={30000}
      position={60000}
      live={false}
      seek={vi.fn()}
    />,
  );
  const rail = view.container.firstElementChild as HTMLDivElement;
  vi.spyOn(rail, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 614, 28));
  expect(screen.getByRole("button", { name: /录像缺口/ })).toHaveStyle({
    width: String(100 / 600) + "%",
  });
  fireEvent.pointerMove(rail, { clientX: 306 });
  expect(screen.getByRole("tooltip")).toHaveTextContent("录像缺口 · 00:00:29.900 – 00:00:30");
  fireEvent.pointerMove(rail, { clientX: 307 });
  expect(screen.getByRole("tooltip")).toHaveTextContent("00:00:30 恢复后的主题");
  expect(view.container.querySelector("[data-topic-range]")).toHaveStyle({
    left: "50%",
    width: "50%",
  });
});

it("半小时回放按整场跨度收敛轨道刻度，完整主题仍可悬停定位", () => {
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

it("三小时回放最多显示十二个刻度，未画刻度的主题和断流仍能定位", () => {
  const end = 180 * 60_000;
  const topics = Array.from({ length: 180 }, (_, n) =>
    topic(String(n), n * 60_000, (n + 1) * 60_000, "第" + String(n) + "分钟"),
  );
  const view = render(
    <PlaybackRail
      ref={createRef<HTMLInputElement>()}
      topics={topics}
      items={[{ kind: "GAP", segment_id: null, start_ms: 90_000, end_ms: 92_000 }]}
      end={end}
      position={0}
      live={false}
      seek={vi.fn()}
    />,
  );
  const rail = view.container.firstElementChild as HTMLDivElement;
  vi.spyOn(rail, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 614, 28));
  expect(rail.querySelectorAll("[data-topic-node]")).toHaveLength(12);
  expect(rail.querySelector("[data-topic-node='1']")).toBeNull();
  fireEvent.pointerMove(rail, { clientX: 11 });
  expect(screen.getByRole("tooltip")).toHaveTextContent("00:01:12 第1分钟");
  fireEvent.pointerMove(rail, { clientX: 12 });
  expect(screen.getByRole("tooltip")).toHaveTextContent("录像缺口 · 00:01:30 – 00:01:32");
});

it("进度条只显示最多十五字且不带省略号的短主题名", () => {
  const heading =
    "开篇闲谈：建议留后路，心理压力更小；市场大幅调整、情绪冰点；博主复盘科创追高者被反复套";
  expect(railTopicLabel(heading)).toBe("开篇闲谈");
  expect(railTopicLabel("市场大幅调整、情绪冰点；博主复盘追高者被反复套")).toBe(
    "市场大幅调整、情绪冰点",
  );
  const capped = railTopicLabel("这是一个没有任何标点但是明显超过进度条展示长度的完整标题");
  expect(capped).toBe("这是一个没有任何标点但是明显超");
  expect(Array.from(capped)).toHaveLength(15);
  expect(capped).not.toContain("…");
  expect(railTopicLabel("直播房间布置与灯光讨论（含节日布置与互动）")).toBe(
    "直播房间布置与灯光讨论",
  );
  expect(railTopicLabel("直播房间布置与灯光讨论（含节日…")).toBe("直播房间布置与灯光讨论");
  expect(railTopicLabel("黑寡妇的坚守")).toBe("黑寡妇的坚守");
  expect(railTopicLabel("完整主题（含案例）")).toBe("完整主题（含案例）");
  expect(railTopicLabel("……")).toBe("");

  const view = render(
    <PlaybackRail
      ref={createRef<HTMLInputElement>()}
      topics={[topic("long", 10_000, 20_000, heading)]}
      items={[{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 60_000 }]}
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
  fireEvent.pointerMove(rail, { clientX: 7 + (600 * 15_000) / 60_000 });
  const tooltip = screen.getByRole("tooltip");
  expect(tooltip).toHaveTextContent("00:00:15 开篇闲谈");
  expect(tooltip).not.toHaveTextContent("建议留后路");
  expect(tooltip).toHaveClass("w-max", "flex-col", "@min-[22rem]:flex-row");
  expect(screen.getByText("开篇闲谈")).toHaveClass("whitespace-nowrap");
  expect(screen.getByText("开篇闲谈")).not.toHaveClass("truncate");
});

it("拖动时只为停留的可播点请求静音预览，跨缺口或取消不沿用旧画面", async () => {
  vi.useFakeTimers();
  const load = vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
  const seek = vi.fn();
  const src = vi.spyOn(HTMLMediaElement.prototype, "src", "set");
  try {
    render(
      <PlaybackRail
        ref={createRef<HTMLInputElement>()}
        previewBase="/api/v1/live-sessions/s"
        items={[
          { kind: "VIDEO", segment_id: "part", start_ms: 20000, end_ms: 40000 },
          { kind: "GAP", segment_id: null, start_ms: 25000, end_ms: 28000 },
        ]}
        topics={[topic("x", 20000, 40000, "原始主题")]}
        origin={20000}
        end={40000}
        position={20000}
        live={false}
        seek={seek}
      />,
    );
    const rail = screen.getByRole("slider");
    Object.defineProperty(rail, "setPointerCapture", { value: vi.fn() });
    fireEvent.pointerDown(rail, { pointerId: 1 });
    const move = (value: string) => fireEvent.change(rail, { target: { value } });
    move("21300");
    await act(() => vi.advanceTimersByTimeAsync(250));
    move("24000");
    expect(src).not.toHaveBeenCalled();
    await act(() => vi.advanceTimersByTimeAsync(330));
    expect(src).toHaveBeenCalledExactlyOnceWith("/api/v1/live-sessions/s/playback/part");
    const probe = src.mock.instances[0] as HTMLVideoElement;
    expect(probe.muted).toBe(true);
    fireEvent.loadedMetadata(probe);
    expect(probe.currentTime).toBe(4);
    expect(screen.getByRole("tooltip")).toHaveTextContent("预览 00:00:04原始主题");
    move("26000");
    expect(load).toHaveBeenCalledOnce();
    expect(screen.getByRole("tooltip")).toHaveTextContent("录像缺口");
    expect(document.querySelector("canvas")).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(src).toHaveBeenCalledOnce();
    move("30000");
    fireEvent.pointerCancel(rail);
    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(src).toHaveBeenCalledOnce();
    expect(seek).not.toHaveBeenCalled();
    expect(screen.queryByRole("tooltip")).toBeNull();
  } finally {
    load.mockRestore();
    src.mockRestore();
    vi.useRealTimers();
  }
});
