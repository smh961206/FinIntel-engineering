import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { confirmedGap, gapTarget } from "./confirmedGap";
import { playbackView } from "./playbackTime";

type Span = ApiSchemas["PlaybackSpan"];
type Playback = ApiSchemas["LivePlayback"];
const video = (id: string, start: number, end: number): Span => ({
  kind: "VIDEO",
  segment_id: id,
  start_ms: start,
  end_ms: end,
});
const gap: Span = {
  kind: "GAP",
  segment_id: null,
  start_ms: 1000,
  end_ms: 1500,
  gap_cause: "DISCONNECT",
  gap_precision: "PTS",
};
const before = video("first", 0, 1000);
const after = video("second", 1500, 2600);
const index = (...items: Span[]): Playback => ({ session_id: "session", items });
const between = index(before, gap, after);
const internal: Playback = { ...index(video("inside", 0, 2600)), media_gaps: [gap] };
const expected = { start: 1000, end: 1500 };

it("跨片必须恰好命中已确认起点，返回原始时间且不修改索引", () => {
  const source = {
    ...index(
      {
        ...gap,
        start_ms: 0,
        end_ms: 300,
        gap_cause: "CAPTURE_PAUSE",
        gap_precision: "WALL_CLOCK_ESTIMATE",
      },
      { ...before, start_ms: 300 },
      gap,
      after,
    ),
    playback_origin_ms: 300,
  };
  const original = structuredClone(source);
  expect(confirmedGap(source, 1000)).toEqual(expected);
  expect(source).toEqual(original);
  for (const start of [0, 700, 999, 1001, 1499, 1500, NaN, Infinity, 1000.1, -1]) {
    expect(confirmedGap(source, start)).toBeNull();
  }
});

it("片内双轨缺口允许同片、跨连续原件和落在下一片首帧", () => {
  expect(confirmedGap(internal, 1000)).toEqual(expected);
  expect(
    confirmedGap(
      { ...internal, items: [video("a", 0, 1220), video("b", 1220, 1500), after] },
      1000,
    ),
  ).toEqual(expected);
  expect(confirmedGap({ ...internal, items: [before, video("b", 1000, 2600)] }, 1000)).toEqual(
    expected,
  );
  expect(confirmedGap({ ...internal, media_gaps: [{ ...gap, end_ms: 1001 }] }, 1000)).toEqual({
    start: 1000,
    end: 1001,
  });
});

it.each([
  { gap_cause: "UNKNOWN" },
  { gap_cause: null },
  { gap_cause: "MANUAL_STOP" },
  { gap_cause: "CAPTURE_PAUSE" },
  { gap_precision: "WALL_CLOCK_ESTIMATE" },
  { gap_precision: "UNKNOWN" },
  { gap_precision: null },
  { audio_continuous: true },
  { segment_id: "bogus" },
  { kind: "UNAVAILABLE" },
  { end_ms: null },
  { end_ms: 1000 },
  { end_ms: 1000.5 },
  { end_ms: NaN },
  { end_ms: Number.MAX_SAFE_INTEGER + 1 },
] satisfies Partial<Span>[])("证据不完整或有矛盾时不越过 %j", (change) => {
  const unsafe = { ...gap, ...change };
  expect(confirmedGap(index(before, unsafe, after), 1000)).toBeNull();
  expect(confirmedGap({ ...internal, media_gaps: [unsafe] }, 1000)).toBeNull();
});

it("不把片界容差或临时不可用当作双轨缺口，不凭空档推算", () => {
  const edge = { ...gap, gap_cause: "UNKNOWN" as const, end_ms: 1034 };
  expect(confirmedGap(index(before, edge, { ...after, start_ms: 1034 }), 1000)).toBeNull();
  const view = playbackView(index(before, edge, { ...after, start_ms: 1034 }));
  expect(view.items).toHaveLength(2);
  expect(confirmedGap(view, 1000)).toBeNull();
  expect(confirmedGap(index(before, after), 1000)).toBeNull();
  expect(confirmedGap(index(before, gap), 1000)).toBeNull();
  expect(confirmedGap(index(gap, after), 1000)).toBeNull();
  expect(confirmedGap({ ...internal, media_gap_pending: true }, 1000)).toBeNull();
  expect(confirmedGap({ ...between, media_gap_pending: true }, 1000)).toBeNull();
});

it("相邻冲突、缺口重叠、片内无连续原件或恢复点不是可播放归档时不越过", () => {
  for (const source of [
    index(before, gap, { ...after, start_ms: 1501 }),
    index({ ...before, end_ms: 999 }, gap, after),
    index(before, gap, { ...after, end_ms: null }),
    index(before, gap, { ...after, kind: "UNAVAILABLE", segment_id: null }),
    index(before, gap, { ...after, segment_id: before.segment_id }),
    index(after, gap, before),
    index(before, { ...gap, start_ms: 999 }, after),
    { ...between, media_gaps: [gap] },
    { ...internal, media_gaps: [gap, gap] },
    { ...internal, media_gaps: [gap, { ...gap, start_ms: 1200, end_ms: 1800 }] },
    { ...internal, media_gaps: [gap, { ...gap, start_ms: 1500, end_ms: 1900 }] },
    { ...internal, media_gaps: [{ ...gap, start_ms: 600, end_ms: 1000 }, gap] },
    { ...internal, items: [video("a", 0, 1100), video("b", 1200, 2700)] },
    { ...internal, items: [video("a", 0, 1300), video("b", 1200, 2700)] },
    { ...internal, items: [video("only", 0, 1500)] },
    {
      ...internal,
      items: [
        video("a", 0, 1100),
        { ...video("b", 1100, 1550), kind: "UNAVAILABLE", segment_id: null },
      ],
    },
  ] satisfies Playback[])
    expect(confirmedGap(source, 1000)).toBeNull();
  for (const segment_id of [null, "", " "])
    expect(confirmedGap(index(before, gap, { ...after, segment_id }), 1000)).toBeNull();
});

it("不以直播窗口作恢复点，另有后续在播窗口不改变历史归档的证据", () => {
  const live = { run_id: "live", start_ms: 1500, end_ms: 5000 };
  expect(confirmedGap({ ...index(before, gap), live }, 1000)).toBeNull();
  expect(confirmedGap({ ...internal, live }, 1000)).toBeNull();
  expect(confirmedGap({ ...between, live: { ...live, start_ms: 2600 } }, 1000)).toEqual(expected);
});

it("诊断回放限定本场和当前端点，最多回看五秒且不跨前一缺口", () => {
  const request = { sessionId: "session", start: 1000, end: 1500, side: "before" as const };
  expect(gapTarget(between, request)).toBe(0);
  expect(gapTarget(internal, { ...request, side: "after" })).toBe(1500);
  expect(gapTarget(internal, { ...request, sessionId: "other" })).toBeNull();
  expect(gapTarget(internal, { ...request, end: 1501 })).toBeNull();
  expect(gapTarget({ ...internal, media_gap_pending: true }, request)).toBeNull();
  expect(
    gapTarget({ ...internal, media_gaps: [{ ...gap, start_ms: 300, end_ms: 700 }, gap] }, request),
  ).toBe(700);
  expect(gapTarget(index(before, gap), request)).toBeNull();
  const longer = {
    ...index(video("v", 0, 30000)),
    media_gaps: [{ ...gap, start_ms: 18000, end_ms: 19500 }],
  };
  expect(gapTarget(longer, { ...request, start: 18000, end: 19500 })).toBe(13000);
});
