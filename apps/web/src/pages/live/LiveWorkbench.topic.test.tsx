import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { first, last, render, session, timeline } from "../../test/liveWorkbench";
import { LiveWorkbench } from "./LiveWorkbench";

const entry = timeline.entries[0];
if (!entry) throw new Error("缺少主题样本");
const target = {
  ...entry,
  entry_key: 'topic"]',
  position: 1,
  anchor_ids: [last.anchor_id, first.anchor_id],
};
const topics = { ...timeline, entries: [entry, target], missing_ranges: [] };
function open() {
  const button = screen
    .getAllByRole("button", { name: "查看关联逐字稿" })
    .find((item) => item.dataset.topicEntry === target.entry_key);
  if (!button) throw new Error("缺少关联入口");
  return button;
}
const back = () => screen.getByRole("button", { name: "返回原主题" });

it("无录像时按主题主锚点跨页找到合句，键盘可回到同名原主题", async () => {
  const user = userEvent.setup();
  const load = vi.fn();
  const view = (ready: boolean) => (
    <LiveWorkbench
      session={session}
      timeline={topics}
      segments={
        ready
          ? [
              { ...first, audio_gap_after: false },
              { ...last, sequence_no: 1, start_ms: first.end_ms },
            ]
          : [first]
      }
      openPanel="时间轴"
      hasMore={!ready}
      pagination={{ cursor: ready ? null : "p1", busy: false, failed: false, count: 1, load }}
    />
  );
  const { rerender } = render(view(false));
  const trigger = open();
  trigger.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByText("正在查找关联分片")).toBeVisible();
  rerender(view(false));
  expect(load).toHaveBeenCalledTimes(1);
  rerender(view(true));
  expect(screen.getByText("已定位关联分片")).toBeVisible();
  expect(screen.getByText(first.text + last.text)).toHaveFocus();
  await user.click(back());
  expect(trigger).toHaveFocus();
});

it("主锚点缺失不取同时间或次要引用，历史主题缺少关联时无跳转", () => {
  const { rerender } = render(
    <LiveWorkbench
      session={session}
      segments={[first]}
      timeline={{
        ...topics,
        entries: [
          { ...entry, anchor_ids: [] },
          { ...target, start_ms: first.start_ms },
        ],
      }}
      openPanel="时间轴"
    />,
  );
  expect(screen.getByText("未保留关联逐字稿")).toBeVisible();
  fireEvent.click(open());
  expect(screen.getByText("未找到关联分片")).toBeVisible();
  expect(screen.getByText(first.text)).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(back());
  rerender(
    <LiveWorkbench
      session={session}
      segments={[last, { ...first, anchor_id: last.anchor_id }]}
      timeline={topics}
      openPanel="时间轴"
    />,
  );
  fireEvent.click(open());
  expect(screen.getByText("关联分片不唯一，无法定位")).toBeVisible();
});

it("主动阅读终止迟到的定位，再次跳转可重新查询；版本变化停止追读并降级返回", () => {
  const load = vi.fn();
  const view = (segments = [first], version = "v1", cursor = "1", failed = false) => (
    <LiveWorkbench
      session={session}
      segments={segments}
      timeline={{ ...topics, version_id: version }}
      openPanel="时间轴"
      hasMore
      pagination={{ cursor, busy: false, failed, count: 1, load }}
    />
  );
  const { rerender } = render(view());
  fireEvent.click(open());
  fireEvent.wheel(screen.getByText(first.text), { deltaY: 120 });
  rerender(view([first, last]));
  expect(screen.getByText(last.text)).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(back());
  rerender(view());
  fireEvent.click(open());
  expect(load).toHaveBeenCalledTimes(2);
  rerender(view([first], "v1", "2", true));
  expect(screen.getByText("关联分片读取失败")).toBeVisible();
  rerender(view([first], "v2", "2"));
  expect(screen.getByText(/时间轴已更新/)).toBeVisible();
  expect(load).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("button", { name: "返回原主题" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "查看当前时间轴" }));
  expect(open()).not.toHaveFocus();
});

it("关联定位保留两栏搜索，暂停旧搜索补页并沿用十页上限，手动补载可继续定位", () => {
  const load = vi.fn();
  const view = (count: number, ready = false) => (
    <LiveWorkbench
      session={session}
      timeline={topics}
      segments={ready ? [first, last] : [first]}
      hasMore
      pagination={{ cursor: String(count), busy: false, failed: false, count, load }}
    />
  );
  const { rerender } = render(view(1));
  const search = screen.getByLabelText("搜索整场逐字稿");
  fireEvent.change(search, { target: { value: "目标" } });
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  const topicSearch = screen.getByLabelText("搜索整场时间轴");
  fireEvent.change(topicSearch, { target: { value: "板块" } });
  fireEvent.click(open());
  expect(search).toHaveValue("目标");
  expect(screen.queryByText("正在搜索整场逐字稿")).toBeNull();
  for (let i = 2; i <= 12; i++) rerender(view(i));
  expect(load).toHaveBeenCalledTimes(10);
  expect(screen.getByText(/已暂停自动加载/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "加载更多逐字稿" }));
  rerender(view(13, true));
  expect(screen.getByText(last.text)).toHaveFocus();
  expect(load).toHaveBeenCalledTimes(11);
  fireEvent.click(back());
  expect(topicSearch).toHaveValue("板块");
  expect(open()).toHaveFocus();
});

it.each(["撤下", "替换主锚点", "重复主锚点"])(
  "刷新后%s时撤下旧的关联高亮，不再声称已定位",
  (change) => {
    const page = (segments: (typeof first)[]) => (
      <LiveWorkbench session={session} segments={segments} timeline={topics} openPanel="时间轴" />
    );
    const view = render(page([first, last]));
    fireEvent.click(open());
    expect(screen.getByText("已定位关联分片")).toBeVisible();
    expect(screen.getByText(last.text)).toHaveAttribute("aria-pressed", "true");
    view.rerender(
      page(
        change === "撤下"
          ? [first]
          : change === "替换主锚点"
            ? [first, { ...last, anchor_id: "new" }]
            : [{ ...first, anchor_id: last.anchor_id }, last],
      ),
    );
    expect(screen.queryByText("已定位关联分片")).toBeNull();
    expect(
      screen.getByText(change === "重复主锚点" ? "关联分片不唯一，无法定位" : "未找到关联分片"),
    ).toBeVisible();
    expect(screen.queryByText(last.text)?.getAttribute("aria-pressed")).not.toBe("true");
    view.rerender(page([first, last]));
    expect(screen.queryByText("未找到关联分片")).toBeNull();
    expect(screen.getByText(last.text)).toHaveAttribute("aria-pressed", "false");
    expect(back()).toBeEnabled();
  },
);

it("刷新后找回主锚点时清除过期提示，不自动跳过用户正在阅读的句子", () => {
  const view = (segments: (typeof first)[]) => (
    <LiveWorkbench session={session} segments={segments} timeline={topics} openPanel="时间轴" />
  );
  const { rerender } = render(view([first]));
  fireEvent.click(open());
  expect(screen.getByText("未找到关联分片")).toBeVisible();
  rerender(view([first, last]));
  expect(screen.queryByText("未找到关联分片")).toBeNull();
  expect(screen.queryByText("已定位关联分片")).toBeNull();
  expect(screen.getByText(last.text)).not.toHaveFocus();
});

it("合句的次片主锚点被替换后，同一句首不能保留错误来源", () => {
  const page = (anchor: string) => (
    <LiveWorkbench
      session={session}
      timeline={topics}
      openPanel="时间轴"
      segments={[
        { ...first, audio_gap_after: false },
        { ...last, sequence_no: 1, start_ms: first.end_ms, anchor_id: anchor },
      ]}
    />
  );
  const view = render(page(last.anchor_id));
  fireEvent.click(open());
  expect(screen.getByText(first.text + last.text)).toHaveFocus();
  view.rerender(page("new"));
  expect(screen.getByText(first.text + last.text)).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByText("未找到关联分片")).toBeVisible();
});
