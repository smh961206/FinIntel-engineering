import { act, fireEvent, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { LiveWorkbench } from "./LiveWorkbench";
import { first, session, render } from "../../test/liveWorkbench";
import { playbackReading } from "./playbackReading";
import { transcriptSentences } from "./transcriptGroups";

const line = {
  ...first,
  start_ms: 1000,
  end_ms: 9000,
  text: "第一句。第二句。",
  word_times: [
    { offset: 0, until: 1, start_ms: 1000, end_ms: 1300 },
    { offset: 4, until: 5, start_ms: 5000, end_ms: 5200 },
  ],
};

function openPlayer() {
  render(
    <LiveWorkbench
      session={session}
      segments={[line]}
      timeline={null}
      playback={{
        session_id: session.id,
        items: [{ kind: "VIDEO", start_ms: 0, end_ms: 20000, segment_id: "a" }],
      }}
    />,
  );
  const video = screen.getByLabelText<HTMLVideoElement>("录像播放器");
  Object.defineProperties(video, {
    readyState: { value: 4 },
    duration: { value: 20 },
    buffered: { value: { length: 1, start: () => 0, end: () => 20 } },
  });
  return {
    video,
    rail: screen.getByLabelText("会话回放位置"),
    one: screen.getByRole("button", { name: "第一句。" }),
    two: screen.getByRole("button", { name: "第二句。" }),
  };
}

it("点句原地跳转，忽略定位中的旧帧，用 seeked 实测时间同时校准高亮与字幕", () => {
  const { video, rail, one, two } = openPlayer();
  fireEvent.click(two);
  expect(screen.getByLabelText("录像播放器")).toBe(video);
  expect(video.currentTime).toBe(5);
  expect(two).toHaveAttribute("data-playing-transcript", "true");
  Object.defineProperty(video, "seeking", { value: true, configurable: true });
  fireEvent.timeUpdate(video, { target: { currentTime: 1.1 } });
  expect(rail).toHaveValue("5000");
  Object.defineProperty(video, "seeking", { value: false });
  video.currentTime = 4.964;
  fireEvent.seeked(video);
  expect(rail).toHaveValue("4964");
  expect(one).toHaveAttribute("data-playing-transcript", "true");
  expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent("第一句。");
  fireEvent.click(one);
  expect(video.currentTime).toBe(1);
  expect(video.paused).toBe(true);
});

it("页面和进度条方向键都从实际播放头步进，连续按键不累积上次上报的偏差", () => {
  const { video, rail } = openPlayer();
  fireEvent.timeUpdate(video, { target: { currentTime: 2 } });
  video.currentTime = 2.378;
  fireEvent.keyDown(window, { key: "ArrowRight" });
  expect(video.currentTime).toBe(7.378);
  video.currentTime = 7.555;
  fireEvent.keyDown(rail, { key: "ArrowLeft" });
  expect(video.currentTime).toBe(2.555);
});

it("高倍速时按句界补读一次媒体时钟，卡顿不提前高亮，恢复后无需等待 timeupdate", () => {
  vi.useFakeTimers();
  try {
    const { video, one, two } = openPlayer();
    Object.defineProperty(video, "paused", { value: false });
    fireEvent.change(screen.getByRole("combobox", { name: "播放速度" }), {
      target: { value: "3" },
    });
    fireEvent.playing(video);
    fireEvent.timeUpdate(video, { target: { currentTime: 4.4 } });
    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(one).toHaveAttribute("data-playing-transcript", "true");
    fireEvent.timeUpdate(video, { target: { currentTime: 4.7 } });
    video.currentTime = 5.012;
    act(() => {
      vi.advanceTimersByTime(100);
    });
    expect(two).toHaveAttribute("data-playing-transcript", "true");
    expect(screen.getByRole("note", { name: "视频字幕" })).toHaveTextContent("第二句。");
  } finally {
    vi.useRealTimers();
  }
});

it("三倍速长句中也按实测时钟补齐进度，等待和暂停期间不推进", () => {
  vi.useFakeTimers();
  try {
    const { video, rail, one } = openPlayer();
    Object.defineProperty(video, "paused", { value: false });
    fireEvent.change(screen.getByRole("combobox", { name: "播放速度" }), {
      target: { value: "3" },
    });
    fireEvent.playing(video);
    fireEvent.timeUpdate(video, { target: { currentTime: 2 } });
    const tick = (time: number) => {
      video.currentTime = time;
      act(() => {
        vi.advanceTimersByTime(125);
      });
    };
    tick(2.337);
    expect(rail).toHaveValue("2337");
    expect(one).toHaveAttribute("data-playing-transcript", "true");
    fireEvent.waiting(video);
    tick(2.5);
    expect(rail).toHaveValue("2337");
    fireEvent.playing(video);
    tick(2.601);
    expect(rail).toHaveValue("2601");
    fireEvent.pause(video);
    tick(3);
    expect(rail).toHaveValue("2601");
  } finally {
    vi.useRealTimers();
  }
});

it("长稿索引保留重叠片首个命中、指定片优先和空白边界", () => {
  const lines = Array.from({ length: 10000 }, (_, i) => ({
    ...first,
    id: String(i),
    start_ms: i * 1000,
    end_ms: i * 1000 + 800,
  }));
  const nested = { ...first, id: "nested", start_ms: 9999200, end_ms: 9999400 };
  const chosen = transcriptSentences([nested], [])[0];
  const index = playbackReading([...lines, nested], []);
  expect(index.sourceAt(9999300)?.id).toBe("9999");
  expect(index.sourceAt(9999300, chosen)?.id).toBe("nested");
  expect(index.sourceAt(9999400, chosen)?.id).toBe("9999");
  expect(index.sourceAt(9999800)).toBeUndefined();
  expect(index.nextBoundary(9999200)).toBe(9999400);
  expect(index.nextBoundary(9999800)).toBeUndefined();
});
