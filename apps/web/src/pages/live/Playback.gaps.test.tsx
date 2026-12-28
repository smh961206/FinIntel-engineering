import { act, fireEvent, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { render, session } from "../../test/liveWorkbench";
import { LiveWorkbench } from "./LiveWorkbench";

const gap = {
  kind: "GAP",
  start_ms: 4000,
  end_ms: 7000,
  segment_id: null,
  gap_precision: "PTS",
  gap_cause: "DISCONNECT",
} as const;
const before = { kind: "VIDEO", start_ms: 0, end_ms: 4000, segment_id: "before" } as const;
const after = { kind: "VIDEO", start_ms: 7000, end_ms: 12000, segment_id: "after" } as const;
const archive: ApiSchemas["LivePlayback"] = { session_id: session.id, items: [before, gap, after] };
function view(data = archive) {
  return <LiveWorkbench session={session} segments={[]} timeline={null} playback={data} />;
}
function video() {
  return screen.getByLabelText<HTMLVideoElement>("录像播放器");
}
function slider() {
  return screen.getByRole("slider", { name: "会话回放位置" });
}
function action(name: string) {
  return screen.getByRole("button", { name });
}
function start() {
  const page = render(view());
  fireEvent.playing(video());
  fireEvent.ended(video());
  expect(slider()).toHaveValue("4000");
  expect(screen.getByText("正在核对后续录像…")).toBeVisible();
  expect(video()).toHaveAttribute("src", expect.stringMatching(/after$/));
  return page;
}

it("画面下方不保留模式栏，仅在已核验断流的画面内设置观看方式", () => {
  const page = render(view());
  const media = screen.getByRole("region", { name: "媒体回放" });
  const frame = media.lastElementChild;
  expect(frame).toContainElement(video());
  expect(frame).toContainElement(action("更多播放选项"));
  expect(screen.queryByRole("group", { name: "回放缺口处理" })).toBeNull();
  fireEvent.click(action("更多播放选项"));
  expect(frame).toContainElement(screen.getByRole("dialog", { name: "播放选项" }));
  expect(action("连续观看")).toHaveAttribute("aria-pressed", "true");
  fireEvent.keyDown(action("连续观看"), { key: "ArrowRight" });
  expect(action("核对原始时间")).toHaveAttribute("aria-pressed", "true");
  expect(slider()).toHaveValue("0");
  fireEvent.keyDown(action("核对原始时间"), { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  page.rerender(view({ ...archive, media_gap_pending: true }));
  fireEvent.click(action("更多播放选项"));
  expect(screen.queryByRole("group", { name: "回放缺口处理" })).toBeNull();
  expect(action("剧场模式")).toBeVisible();
  fireEvent.click(action("更多播放选项"));
  page.rerender(view({ ...archive, items: [before] }));
  fireEvent.click(action("更多播放选项"));
  expect(screen.queryByRole("group", { name: "回放缺口处理" })).toBeNull();
  expect(action("剧场模式")).toBeVisible();
  fireEvent.click(action("更多播放选项"));
});

it("下一片确实播放前不推进进度或显示略过，回查停在原始刻度", () => {
  start();
  fireEvent.canPlay(video());
  expect(slider()).toHaveValue("4000");
  expect(screen.queryByText(/已略过/)).toBeNull();
  fireEvent.playing(video());
  expect(screen.getByText("已略过 3 秒")).toBeVisible();
  expect(slider()).toHaveValue("7000");
  fireEvent.click(action("回看缺口"));
  expect(slider()).toHaveValue("4000");
  expect(screen.getByText("此处断流，已停止回放")).toBeVisible();
  expect(screen.queryByText(/已略过/)).toBeNull();
});

it.each(["请求失败", "暂停", "切换模式", "重新核验", "超时"] as const)(
  "后片核验期间%s停留在原缺口，迟到事件不能重启播放",
  async (reason) => {
    vi.useFakeTimers();
    try {
      const page = start();
      const pending = video();
      switch (reason) {
        case "暂停":
          fireEvent.click(action("暂停"));
          break;
        case "切换模式":
          fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
          fireEvent.click(action("核对原始时间"));
          break;
        case "重新核验":
          page.rerender(view({ ...archive, media_gap_pending: true }));
          break;
        case "请求失败":
          fireEvent.error(pending);
          break;
        case "超时":
          await act(async () => {
            await vi.advanceTimersByTimeAsync(10000);
          });
          break;
      }
      fireEvent.playing(pending);
      expect(slider()).toHaveValue("4000");
      expect(screen.queryByLabelText("录像播放器")).toBeNull();
      expect(screen.queryByText(/已略过/)).toBeNull();
      expect(action("跳过缺口 · 00:00:07")).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  },
);

it("主动定位即使连续观看也保留缺口，切换模式不改变位置，重新打开保留偏好", () => {
  const page = render(view());
  fireEvent.playing(video());
  fireEvent.change(slider(), { target: { value: "5100" } });
  expect(slider()).toHaveValue("5100");
  fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
  fireEvent.click(action("核对原始时间"));
  expect(slider()).toHaveValue("5100");
  page.unmount();
  render(view());
  fireEvent.click(screen.getByRole("button", { name: "更多播放选项" }));
  expect(action("核对原始时间")).toHaveAttribute("aria-pressed", "true");
  fireEvent.playing(video());
  fireEvent.ended(video());
  expect(slider()).toHaveValue("4000");
  expect(screen.queryByLabelText("录像播放器")).toBeNull();
});

it.each(["解码跳跃", "末帧未更新"] as const)(
  "片内%s先核对第一处缺口的恢复位置，不能直接跳到片尾",
  (reason) => {
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
    render(
      view({ session_id: session.id, items: [{ ...before, end_ms: 12000 }], media_gaps: [gap] }),
    );
    const first = video();
    fireEvent.playing(first);
    if (reason === "解码跳跃") {
      first.currentTime = 9;
      fireEvent.timeUpdate(first);
    } else fireEvent.ended(first);
    expect(video()).not.toBe(first);
    expect(slider()).toHaveValue("4000");
    video().currentTime = 7;
    fireEvent.playing(video());
    expect(slider()).toHaveValue("7000");
    expect(screen.getByText("已略过 3 秒")).toBeVisible();
  },
);

it("后片实际起播点还在缺口之前，不把定位失败计为成功", () => {
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  render(
    view({ session_id: session.id, items: [{ ...before, end_ms: 12000 }], media_gaps: [gap] }),
  );
  fireEvent.playing(video());
  video().currentTime = 9;
  fireEvent.timeUpdate(video());
  fireEvent.playing(video());
  expect(slider()).toHaveValue("4000");
  expect(screen.queryByText(/已略过/)).toBeNull();
  expect(screen.getByText(/后续录像未能播放/)).toBeVisible();
});

it("自然播放跨到下一片仍能回查，索引撤回证据后不能再沿用旧缺口", () => {
  const data = {
    ...archive,
    items: [...archive.items, { ...after, segment_id: "third", start_ms: 12000, end_ms: 15000 }],
  };
  const page = render(view(data));
  fireEvent.playing(video());
  fireEvent.ended(video());
  fireEvent.playing(video());
  fireEvent.ended(video());
  expect(slider()).toHaveValue("12000");
  expect(action("回看缺口")).toBeVisible();
  page.rerender(
    view({ ...data, items: [before, { ...gap, gap_cause: "UNKNOWN" }, ...data.items.slice(2)] }),
  );
  expect(screen.queryByRole("button", { name: "回看缺口" })).toBeNull();
  expect(slider()).toHaveValue("12000");
});

it("后片首帧解码在片内时立刻采用实测位置，缺口仍按原始起点回查", () => {
  start();
  video().currentTime = 1.375;
  fireEvent.timeUpdate(video());
  expect(slider()).toHaveValue("4000");
  fireEvent.playing(video());
  expect(slider()).toHaveValue("8375");
  expect(screen.getByText("已略过 3 秒")).toBeVisible();
  fireEvent.click(action("回看缺口"));
  expect(slider()).toHaveValue("4000");
});

it("首帧越过第二个片内缺口时拒绝确认第一处续播", () => {
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  render(
    view({
      ...archive,
      media_gaps: [{ ...gap, start_ms: 8000, end_ms: 9000, gap_precision: "WALL_CLOCK_ESTIMATE" }],
    }),
  );
  fireEvent.playing(video());
  fireEvent.ended(video());
  expect(screen.getByText("正在核对后续录像…")).toBeVisible();
  video().currentTime = 2.2;
  fireEvent.playing(video());
  expect(slider()).toHaveValue("4000");
  expect(screen.queryByText(/已略过/)).toBeNull();
  expect(screen.getByText(/后续录像未能播放/)).toBeVisible();
});

it("断流中的旧收藏只能移除，切换为纯音频后单片和预载请求都限定音轨", () => {
  const key = "finintel.live.bookmarks." + session.id;
  localStorage.setItem(key, "[4500]");
  render(view());
  fireEvent.click(action("重点收藏"));
  expect(action("A-B 循环")).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("button", { name: "设当前为 A 点" })).toBeNull();
  fireEvent.click(action("A-B 循环"));
  expect(action("设为 A 点 00:00:04")).toBeDisabled();
  expect(action("设当前为 A 点")).toBeVisible();
  fireEvent.click(action("A-B 循环"));
  expect(screen.queryByRole("button", { name: "设为 A 点 00:00:04" })).toBeNull();
  expect(screen.getByText("录像暂不可用").closest("button")).toBeDisabled();
  fireEvent.click(action("移除重点 00:00:04"));
  expect(localStorage.getItem(key)).toBeNull();
  fireEvent.keyDown(action("重点收藏"), { key: "Escape" });
  fireEvent.click(action("纯音频"));
  expect(video()).toHaveAttribute("src", expect.stringMatching(/before\?audio_only=true$/));
  for (const node of document.querySelectorAll("video"))
    expect(node.src).toMatch(/\?audio_only=true$/);
  fireEvent.click(action("播放"));
  fireEvent.playing(video());
  fireEvent.ended(video());
  expect(action("收藏当前重点")).toBeDisabled();
  expect(video()).toHaveAttribute("src", expect.stringMatching(/after\?audio_only=true$/));
});
