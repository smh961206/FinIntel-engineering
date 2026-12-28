import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { canLoop } from "./playbackLoop";
import { playbackView } from "./playbackTime";

type Span = ApiSchemas["PlaybackSpan"];
const video = (start_ms: number, end_ms: number): Span => ({
  kind: "VIDEO",
  start_ms,
  end_ms,
  segment_id: "clip" + String(start_ms),
});
const identity = (n: number) => n;
const gap: Span = {
  kind: "GAP",
  start_ms: 2000,
  end_ms: 3000,
  segment_id: null,
  gap_cause: "DISCONNECT",
  gap_precision: "PTS",
};

it("允许连续跨片，拒绝窗口外、反向、空洞、失效片及片内断流", () => {
  const clips = [video(1000, 2000), video(2000, 5000)];
  expect(canLoop(clips, [], identity, 1100, 4100)).toBe(true);
  expect(canLoop(clips, [], identity, 999, 4100)).toBe(false);
  expect(canLoop(clips, [], identity, 4100, 1100)).toBe(false);
  expect(canLoop(clips, [], identity, 1000, 5000)).toBe(false);
  expect(canLoop([video(1000, 2000), video(3000, 5000)], [], identity, 1100, 4100)).toBe(false);
  expect(canLoop([video(1000, 2000), gap, video(3000, 5000)], [], identity, 1100, 4100)).toBe(
    false,
  );
  expect(
    canLoop(
      [video(1000, 2000), { ...gap, kind: "UNAVAILABLE" }, video(3000, 5000)],
      [],
      identity,
      1100,
      4100,
    ),
  ).toBe(false);
  expect(canLoop(clips, [gap], identity, 1100, 4100)).toBe(false);
  expect(canLoop(clips, [gap], identity, 3000, 4100)).toBe(true);
});
it("只有播放索引确认的微小片界允许衔接", () => {
  const view = playbackView({
    session_id: "a",
    items: [video(0, 2000), { ...gap, end_ms: 2002, gap_cause: "UNKNOWN" }, video(2002, 4000)],
  });
  expect(canLoop(view.items, [], view.resolve, 500, 3500)).toBe(true);
});
