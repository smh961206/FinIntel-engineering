import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { advanceSubtitle, buildSubtitleTracks } from "./subtitleTracks";
import { originalSegments } from "./readingEdition";
import { transcriptSentences } from "./transcriptGroups";

function line(index = 0): ApiSchemas["TranscriptSegment"] {
  return {
    id: "fragment-" + String(index),
    part_no: 1,
    sequence_no: index,
    start_ms: index * 10000,
    end_ms: (index + 1) * 10000,
    precision: "SEGMENT",
    raw_version_id: "original",
    corrected_version_id: null,
    anchor_id: "anchor-" + String(index),
    text: "原稿。",
    audio_gap_after: false,
  };
}

const source = line();
const revised = { ...source, text: "校对。", corrected_version_id: "revised" };

it("未校对的旧接口识别文本即原稿，已校对却缺少原稿时不反推", () => {
  expect(buildSubtitleTracks([source], [])(source.id, 1000)).toMatchObject({
    raw: "原稿。",
    corrected: undefined,
    sourceKey: source.id,
  });
  for (const segment of [revised, { ...revised, raw_text: null }, { ...revised, raw_text: "  " }]) {
    expect(buildSubtitleTracks([segment], [])(source.id, 1000)).toMatchObject({
      raw: undefined,
      corrected: "校对。",
      sourceKey: source.id,
    });
  }
});

it("原稿只用本版声学锚点，原句键跨校对版本稳定，两轨按各自真实句首切换", () => {
  const raw = {
    ...source,
    text: "甲。乙。",
    word_times: [
      { offset: 0, until: 1, start_ms: 500, end_ms: 1000 },
      { offset: 2, until: 3, start_ms: 4000, end_ms: 5000 },
    ],
  };
  const corrected = {
    ...revised,
    text: "丙。丁。",
    raw_text: raw.text,
    raw_word_times: raw.word_times,
    word_times: [
      { offset: 0, until: 1, start_ms: 200, end_ms: 400 },
      { offset: 2, until: 3, start_ms: 2000, end_ms: 3000 },
    ],
  };
  const old = buildSubtitleTracks([raw], []);
  const next = buildSubtitleTracks([corrected], []);
  expect(next(source.id, 300)).toMatchObject({ raw: undefined, corrected: "丙。" });
  expect(next(source.id, 1999)).toMatchObject({ raw: "甲。", corrected: "丙。" });
  expect(next(source.id, 2000)).toMatchObject({ raw: "甲。", corrected: "丁。" });
  expect(next(source.id, 4000)).toMatchObject({ raw: "乙。", corrected: "丁。" });
  for (const ms of [300, 1999, 2000, 3999, 4000])
    expect(next(source.id, ms).sourceKey).toBe(old(source.id, ms).sourceKey);
  expect(next(source.id, 3999).sourceKey).not.toBe(next(source.id, 4000).sourceKey);
});

it("校对首句前只采用原稿自己的句首，缺少校对稿仍可按片兜底", () => {
  const input = {
    ...revised,
    raw_text: "原稿。",
    word_times: [{ offset: 0, until: 1, start_ms: 1360, end_ms: 1800 }],
  };
  const untimed = buildSubtitleTracks([input], []);
  expect(untimed(source.id, 1359)).toMatchObject({ raw: undefined, corrected: undefined });
  expect(untimed(source.id, 1360).corrected).toBe("校对。");
  expect(untimed(source.id, 600, undefined, true).raw).toBe("原稿。");
  const timed = buildSubtitleTracks(
    [{ ...input, raw_word_times: [{ offset: 0, until: 1, start_ms: 600, end_ms: 800 }] }],
    [],
  );
  expect(timed(source.id, 600)).toMatchObject({ raw: "原稿。", corrected: undefined });
  expect(buildSubtitleTracks([source], [])(source.id, 0).raw).toBe("原稿。");
});

it("不能将校对稿的词时或模型断点移给原稿，未对齐的句子不按字数推算", () => {
  const segment = {
    ...revised,
    text: "甲乙丙丁",
    raw_text: "一二三四",
    raw_word_times: [],
    word_times: [{ offset: 2, until: 3, start_ms: 2500, end_ms: 3000 }],
    reading_breaks: {
      layout_version_id: "revision",
      source: "model" as const,
      sentence_ends: [2, 4],
      paragraph_ends: [],
      simulated: false,
    },
  };
  const at = buildSubtitleTracks([segment], []);
  expect(at(source.id, 100)).toMatchObject({
    raw: "一二三四",
    corrected: "甲乙",
    sourceKey: source.id,
  });
  expect(at(source.id, 9999)).toMatchObject({
    raw: "一二三四",
    corrected: "丙丁",
    sourceKey: source.id,
  });
  const withoutTimes = buildSubtitleTracks([{ ...segment, raw_text: "一。二。" }], []);
  expect(withoutTimes(source.id, 9999)).toMatchObject({
    raw: "一。二。",
    corrected: "丙丁",
    sourceKey: source.id,
  });
});

it("跨页合句可从两片定位，缺原稿、断序、已确认音频间隔均中断合句", () => {
  const left = { ...source, text: "开盘" };
  const middle = { ...line(1), text: "后", corrected_version_id: "c" };
  const right = { ...line(2), text: "上涨。" };
  const partial = buildSubtitleTracks([left], []);
  const joined = buildSubtitleTracks([left, { ...middle, raw_text: "后" }, right], []);
  expect(partial(left.id, 2000).raw).toBe("开盘");
  expect(joined(left.id, 2000).raw).toBe("开盘后上涨。");
  expect(joined(left.id, 2000).sourceKey).toBe(partial(left.id, 2000).sourceKey);
  expect(joined(right.id, 21000).raw).toBe("开盘后上涨。");
  const interrupted = buildSubtitleTracks([left, middle, right], []);
  expect(interrupted(left.id, 2000).raw).toBe("开盘");
  expect(interrupted(middle.id, 12000)).toMatchObject({ raw: undefined, corrected: "后" });
  expect(interrupted(right.id, 21000).raw).toBe("上涨。");
  expect(buildSubtitleTracks([left, right], [])(left.id, 2000).raw).toBe("开盘");
  expect(
    buildSubtitleTracks([{ ...left, audio_gap_after: true }, line(1)], [])(left.id, 2000).raw,
  ).toBe("开盘");
});

it("字幕使用会话半开区间，缺口、未加载分片或片外绝不沿用上一句", () => {
  const at = buildSubtitleTracks(
    [{ ...revised, raw_text: source.text }],
    [
      { start_ms: 2000, end_ms: 3000 },
      { start_ms: 7000, end_ms: null },
    ],
  );
  const empty = { raw: undefined, corrected: undefined, sourceKey: "" };
  for (const ms of [-1, 2000, 2999, 7000, 10000]) expect(at(source.id, ms)).toEqual(empty);
  expect(at("unknown", 1000)).toEqual(empty);
  for (const ms of [0, 1999, 3000, 6999])
    expect(at(source.id, ms)).toMatchObject({ raw: "原稿。", corrected: "校对。" });
});

it("补页与校对同时到达、再次校对时均保持正在播放的句子，换原始版本或撤稿即释放", () => {
  const head = { ...source, text: "开盘" };
  const partial = buildSubtitleTracks([head], [])(head.id, 300);
  const revision = { ...revised, raw_text: "开盘", text: "开市" };
  const joined = buildSubtitleTracks([revision, { ...line(1), text: "上涨。" }], [])(head.id, 300);
  expect(joined.raw).toBe("开盘上涨。");
  const held = advanceSubtitle(partial, joined, true);
  expect(held).toMatchObject({ raw: "开盘", corrected: undefined });
  expect(advanceSubtitle(held, joined, true)).toBe(held);
  expect(advanceSubtitle(held, joined, false)).toBe(joined);
  const updated = buildSubtitleTracks(
    [
      {
        ...revision,
        corrected_version_id: "v2",
        text: "开盘。下跌。",
        word_times: [
          { offset: 0, until: 1, start_ms: 100, end_ms: 180 },
          { offset: 3, until: 4, start_ms: 3000, end_ms: 3500 },
        ],
      },
    ],
    [],
  );
  const second = advanceSubtitle(joined, updated(head.id, 300), true);
  expect(second?.corrected).toBe("开市");
  expect(advanceSubtitle(second, updated(head.id, 3500), true)?.corrected).toBe("下跌。");
  expect(advanceSubtitle(second, undefined, true)).toBeUndefined();
  expect(advanceSubtitle(second, partial, true)).toBe(partial);
  const replaced = buildSubtitleTracks([{ ...revision, raw_version_id: "other" }], [])(
    head.id,
    300,
  );
  expect(advanceSubtitle(held, replaced, true)).toBe(replaced);
});

it("同片多句没有句首依据时，两轨按各自原分片展示，不用第一句代替整片", () => {
  const input = { ...revised, raw_text: "回落。企稳。", text: "回落。转涨。" };
  const at = buildSubtitleTracks([input], []);
  for (const ms of [0, 2500, 9999]) {
    expect(at(input.id, ms)).toMatchObject({ raw: input.raw_text, corrected: input.text });
  }
});

it("只有部分句首有校时，两轨各自并排保留同一起点的未对齐句，下一可信句首再切换", () => {
  const first = { offset: 0, until: 1, start_ms: 500, end_ms: 850 };
  const input = {
    ...revised,
    raw_text: "回落。企稳。收盘。",
    text: "回落。转涨。收盘。",
    raw_word_times: [first, { offset: 6, until: 7, start_ms: 7000, end_ms: 7400 }],
    word_times: [first, { offset: 3, until: 4, start_ms: 3000, end_ms: 3500 }],
  };
  const at = buildSubtitleTracks([input], []);
  expect(at(input.id, 499)).toMatchObject({ raw: undefined, corrected: undefined });
  expect(at(input.id, 500)).toMatchObject({ raw: "回落。企稳。", corrected: "回落。" });
  expect(at(input.id, 3000)).toMatchObject({ raw: "回落。企稳。", corrected: "转涨。收盘。" });
  expect(at(input.id, 7000)).toMatchObject({ raw: "收盘。", corrected: "转涨。收盘。" });
  const clicked = transcriptSentences(originalSegments([input]), [])[1];
  expect(at(input.id, 3000, clicked, true)).toMatchObject({
    raw: "企稳。",
    corrected: "转涨。收盘。",
  });
  expect(at(input.id, 7000, clicked, true)).toMatchObject({
    raw: "收盘。",
    corrected: "转涨。收盘。",
  });
});

it("同片开头两句没有校时，末句有校时，不用第一句掩盖第二句", () => {
  const input = {
    ...source,
    text: "先看📈。再比较。末句。",
    word_times: [{ offset: 8, until: 9, start_ms: 8100, end_ms: 8500 }],
  };
  const at = buildSubtitleTracks([input], []);
  expect(at(input.id, 8099).raw).toBe("先看📈。再比较。");
  expect(at(input.id, 8100).raw).toBe("末句。");
});

it("后句可信起点正好在片头，不能丢掉同起点的未对齐首句", () => {
  const input = {
    ...source,
    text: "先读。再读。最后。",
    word_times: [
      { offset: 3, until: 4, start_ms: 0, end_ms: 800 },
      { offset: 6, until: 7, start_ms: 6300, end_ms: 7200 },
    ],
  };
  const at = buildSubtitleTracks([input], []);
  expect(at(input.id, 1250).raw).toBe("先读。再读。");
  expect(at(input.id, 6300).raw).toBe("最后。");
});
