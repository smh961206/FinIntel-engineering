import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import {
  groupTranscript,
  transcriptSentences,
  playingSentence,
  anchorTime,
} from "./transcriptGroups";

type Segment = ApiSchemas["TranscriptSegment"];

function segment(sequence: number, texts: string[], endParagraph = false): Segment {
  let offset = 0;
  const sentenceEnds = texts.map((text) => (offset += Array.from(text).length));
  return {
    id: `source-${sequence}`,
    raw_version_id: `raw-${sequence}`,
    anchor_id: `anchor-${sequence}`,
    corrected_version_id: null,
    part_no: 1,
    sequence_no: sequence,
    start_ms: sequence * 30_000,
    end_ms: (sequence + 1) * 30_000,
    precision: "SEGMENT",
    text: texts.join(""),
    reading_breaks: {
      layout_version_id: "semantic-layout",
      source: "model",
      sentence_ends: sentenceEnds,
      paragraph_ends: endParagraph ? [offset] : [],
      simulated: false,
    },
  };
}

it.each([
  ["model", false, "model", true],
  ["model", true, "simulated", false],
  ["deterministic", false, "deterministic", false],
  ["settled_fallback", false, "settled_fallback", false],
  ["simulated", false, "simulated", false],
  ["unknown", false, "unknown", false],
  [null, false, "unknown", false],
  [null, true, "simulated", false],
] as const)(
  "只有已核实的模型结果决定语义边界，来源 %s，模拟 %s",
  (source, simulated, expected, semantic) => {
    const line = segment(0, ["甲".repeat(150) + "。", "乙".repeat(150) + "。"]);
    if (!line.reading_breaks) throw Error("缺少排版");
    if (source) line.reading_breaks.source = source;
    else delete line.reading_breaks.source;
    line.reading_breaks.simulated = simulated;
    const sentences = transcriptSentences([line], []);
    expect(sentences[0]).toMatchObject({ layoutSources: [expected], semanticEnd: semantic });
    expect(groupTranscript(sentences, [])).toHaveLength(semantic ? 1 : 2);
  },
);

it("跨片合句保留全部来源，句末只认实际断点，未加载的后文暂时收句", () => {
  const first = segment(0, ["首片"]);
  const middle = segment(1, ["中间"]);
  const last = segment(2, ["末句。"]);
  for (const line of [first, middle]) {
    if (!line.reading_breaks) throw Error("缺少排版");
    line.reading_breaks.sentence_ends = [];
  }
  if (middle.reading_breaks) middle.reading_breaks.source = "deterministic";
  if (last.reading_breaks) last.reading_breaks.source = "settled_fallback";
  expect(transcriptSentences([first], [])[0]).toMatchObject({
    layoutSources: ["model", "temporary"],
    semanticEnd: false,
    complete: false,
  });
  const sentences = transcriptSentences([first, middle, last], []);
  expect(sentences).toHaveLength(1);
  expect(sentences[0]).toMatchObject({
    text: "首片中间末句。",
    layoutSources: ["model", "deterministic", "settled_fallback"],
    semanticEnd: false,
  });
  if (last.reading_breaks) last.reading_breaks.source = "model";
  expect(transcriptSentences([first, middle, last], [])[0]).toMatchObject({
    layoutSources: ["model", "deterministic"],
    semanticEnd: true,
  });
});

it("跨窗音频连续时忽略仅视频缺口，保留模型选择的连读、句末和段末", () => {
  const left = segment(5, ["如果缩量。"]);
  if (!left.reading_breaks) throw Error("缺少排版");
  left.reading_breaks.sentence_ends = [];
  left.audio_gap_after = false;
  const right = segment(6, ["就先等。", "再看黄金。"], true);
  const gaps = [{ start_ms: left.end_ms - 1, end_ms: right.start_ms + 1 }];
  const lines = transcriptSentences([left, right], gaps);
  expect(lines.map((line) => line.text)).toEqual(["如果缩量。就先等。", "再看黄金。"]);
  expect(lines[0]).toMatchObject({
    sourceIds: [left.id, right.id],
    layoutSources: ["model"],
    semanticEnd: true,
    paragraphEnd: false,
    complete: true,
  });
  expect(lines[1]?.paragraphEnd).toBe(true);
  expect(groupTranscript(lines, gaps)).toHaveLength(1);
});

it("真实缺口独立于回放清单，已选必选段末的半句话仍待确认", () => {
  const before = { ...segment(5, ["如果缩量，"], true), audio_gap_after: true };
  const after = segment(6, ["再看黄金。"]);
  const lines = transcriptSentences([before, after], []);
  expect(lines).toHaveLength(2);
  expect(lines[0]).toMatchObject({
    text: "如果缩量，",
    complete: false,
    paragraphEnd: true,
    layoutSources: ["model"],
  });
  expect(lines[1]?.complete).toBe(true);
  expect(groupTranscript(lines, [])).toHaveLength(2);
  before.reading_breaks = null;
  expect(transcriptSentences([before, after], [])[0]).toMatchObject({
    sourceIds: [before.id],
    complete: false,
    paragraphEnd: true,
  });
});

it("已投影音频缺口的右侧不受录像边界多出 2 毫秒的影响", () => {
  const before = { ...segment(3, ["断流前"]), end_ms: 129112, audio_gap_after: true };
  const after = {
    ...segment(4, ["断流后"]),
    start_ms: 135559,
    audio_gap_after: false,
    reading_breaks: null,
  };
  const last = segment(5, ["继续。"]);
  const gaps = [{ start_ms: 129159, end_ms: 135561 }];
  const lines = transcriptSentences([before, after, last], gaps);
  expect(lines.map((line) => line.text)).toEqual(["断流前", "断流后继续。"]);
  expect(lines[1]?.start_ms).toBe(135559);
  expect(groupTranscript(lines, gaps)).toHaveLength(2);
});

it("连续标志不越过分 P、断号、时间重叠、空白分片或未加载的末尾", () => {
  const first = { ...segment(0, ["尚未说完"]), reading_breaks: null, audio_gap_after: false };
  const next = segment(1, ["后半句。"]);
  for (const second of [
    { ...next, part_no: 2 },
    { ...next, sequence_no: 2 },
    { ...next, start_ms: first.end_ms - 1 },
  ]) {
    const lines = transcriptSentences([first, second], []);
    expect(lines.map((line) => line.text)).toEqual([first.text, second.text]);
    expect(groupTranscript(lines, [])).toHaveLength(2);
  }
  const empty = { ...next, text: "  ", reading_breaks: null, audio_gap_after: false };
  const lines = transcriptSentences([first, empty, segment(2, ["后文。"])], []);
  expect(lines.map((line) => line.text)).toEqual([first.text, "后文。"]);
  expect(lines[0]?.sourceIds).toEqual([first.id]);
  expect(transcriptSentences([first], [])[0]).toMatchObject({ text: first.text, complete: false });
});

it("旧响应保留混合缺口和临时排版，已核实音频连续时不按时间差猜测断句", () => {
  const first = { ...segment(0, ["开头"]), reading_breaks: null };
  const next = { ...segment(1, ["结尾。"]), start_ms: first.end_ms + 2000 };
  const gap = [{ start_ms: first.end_ms, end_ms: null }];
  for (const legacy of [first, { ...first, audio_gap_after: null }]) {
    expect(transcriptSentences([legacy, next], [])).toHaveLength(2);
    expect(transcriptSentences([legacy, segment(1, ["后文。"])], gap)).toHaveLength(2);
  }
  const continuous = { ...first, audio_gap_after: false };
  expect(transcriptSentences([continuous, next], gap).map((line) => line.text)).toEqual([
    "开头结尾。",
  ]);
  const lines = transcriptSentences([{ ...continuous, text: "一句。" }, next], gap);
  expect(lines).toHaveLength(2);
  expect(groupTranscript(lines, gap)).toHaveLength(1);
});

it("AI 超长段落在完整句子之间拆分，保留原文与同片时间", () => {
  const texts = Array.from({ length: 14 }, (_, index) => `第${index + 1}句${"黄金".repeat(11)}。`);
  const source = segment(0, texts, true);
  const sentences = transcriptSentences([source], []);
  const paragraphs = groupTranscript(sentences, []);
  expect(paragraphs).toHaveLength(2);
  expect(paragraphs[0]?.lines).toHaveLength(6);
  expect(paragraphs.flatMap((paragraph) => paragraph.lines)).toEqual(sentences);
  expect(sentences.map((sentence) => sentence.text)).toEqual(texts);
  for (const paragraph of paragraphs) {
    expect(
      Array.from(paragraph.lines.map((sentence) => sentence.text).join("")).length,
    ).toBeLessThanOrEqual(350);
    expect(paragraph.start_ms).toBe(source.start_ms);
    expect(paragraph.lines.every((sentence) => sentence.start_ms === source.start_ms)).toBe(true);
  }
});

it("语义段落合理时保留 AI 边界，超出两分钟时按完整句子的真实时间拆分", () => {
  const sources = Array.from({ length: 5 }, (_, index) =>
    segment(index, [`第${index + 1}个观点。`], index === 4),
  );
  const paragraphs = groupTranscript(transcriptSentences(sources, []), []);
  expect(paragraphs.map((paragraph) => paragraph.lines.length)).toEqual([3, 2]);
  expect(paragraphs.map((paragraph) => paragraph.start_ms)).toEqual([0, 90_000]);

  const reasonable = segment(
    0,
    Array.from({ length: 8 }, () => "黄金观点。"),
    true,
  );
  expect(groupTranscript(transcriptSentences([reasonable], []), [])).toHaveLength(1);
  const atCharacterLimit = segment(
    0,
    Array.from({ length: 2 }, () => `${"长".repeat(174)}。`),
    true,
  );
  expect(groupTranscript(transcriptSentences([atCharacterLimit], []), [])).toHaveLength(1);
  expect(groupTranscript(transcriptSentences(sources.slice(0, 4), []), [])).toHaveLength(1);
});

it("单个超长完整句子保持连续，其后的句子独立排段", () => {
  const long = `${"长".repeat(351)}。`;
  const next = "下一句话。";
  const source = segment(0, [long, next], true);
  const groups = groupTranscript(transcriptSentences([source], []), []);
  expect(groups.map((group) => group.lines.map((line) => line.text))).toEqual([[long], [next]]);
  expect(groups.map((group) => group.start_ms)).toEqual([0, 0]);

  const fragments = Array.from({ length: 4 }, (_, sequence) => {
    const source = segment(sequence, ["延续"]);
    return {
      ...source,
      reading_breaks: {
        layout_version_id: "semantic-layout",
        sentence_ends: [],
        paragraph_ends: [],
        simulated: false,
      },
    };
  });
  const sentences = transcriptSentences(
    [...fragments, segment(4, ["观点。"]), segment(5, [next], true)],
    [],
  );
  const timedGroups = groupTranscript(sentences, []);
  expect(timedGroups.map((group) => group.start_ms)).toEqual([0, 150_000]);
  expect(timedGroups[0]?.lines[0]).toMatchObject({
    text: "延续延续延续延续观点。",
    start_ms: 0,
    end_ms: 150_000,
    complete: true,
  });
});

it("片头静音和同片后句都按精确发声起点定位", () => {
  const line = segment(0, ["先😀。", "后。"]);
  line.word_times = [
    { offset: 0, until: 1, start_ms: 1340, end_ms: 2020 },
    { offset: 3, until: 4, start_ms: 6040, end_ms: 6320 },
  ];
  const parts = transcriptSentences([line], []);
  expect(anchorTime(line)).toBe(1340);
  expect(parts.map((s) => [s.start_ms, s.end_ms, s.timing])).toEqual([
    [1340, 6040, "sentence"],
    [6040, 30000, "sentence"],
  ]);
  expect(playingSentence(parts, line, 1100)).toBeUndefined();
  expect(playingSentence(parts, line, 1340)).toBe(parts[0]);
  expect(playingSentence(parts, line, 6039)).toBe(parts[0]);
  expect(playingSentence(parts, line, 6040, parts[0])).toBe(parts[1]);
  expect(line.start_ms).toBe(0);
});
it("句首对不上时沿用附近语音起点，跨片保留真实片头", () => {
  const line = segment(0, ["开始。", "后来"]);
  line.word_times = [
    { offset: 0, until: 2, start_ms: 500, end_ms: 1600 },
    { offset: 4, until: 5, start_ms: 4300, end_ms: 4800 },
  ];
  if (line.reading_breaks) line.reading_breaks.sentence_ends = [3];
  const next = segment(1, ["结束。", "回顾。"]);
  next.word_times = [{ offset: 3, until: 5, start_ms: 35800, end_ms: 36000 }];
  const parts = transcriptSentences([line, next], []);
  expect(parts[1]).toMatchObject({
    text: "后来结束。",
    start_ms: 500,
    end_ms: 35800,
  });
  expect(parts[1]?.timing).toBe("nearby");
  expect(playingSentence(parts, next, 31100)).toBe(parts[1]);
  expect(playingSentence(parts, next, 36000)).toBe(parts[2]);
  expect(anchorTime(next)).toBe(30000);
  expect(transcriptSentences([line, next], [{ start_ms: 29900, end_ms: 30100 }])).toHaveLength(4);
});

it("对不上的同片后句回到真实片头，精确后句仍按估计起点切换", () => {
  const source = segment(0, ["甲乙。", "丙丁。", "小结。"]);
  source.word_times = [
    { offset: 0, until: 1, start_ms: 1200, end_ms: 4800 },
    { offset: 6, until: 7, start_ms: 5800, end_ms: 7500 },
  ];
  const parts = transcriptSentences([source], []);
  expect(parts.map((s) => s.start_ms)).toEqual([1200, 1200, 5800]);
  expect(parts[1]?.timing).toBe("nearby");
  expect(parts[2]?.timing).toBe("sentence");
  expect(playingSentence(parts, source, 1200)).toBe(parts[0]);
  expect(playingSentence(parts, source, 1200, parts[1])).toBe(parts[1]);
  expect(playingSentence(parts, source, 3100, parts[1])).toBe(parts[1]);
  expect(playingSentence(parts, source, 5800, parts[1])).toBe(parts[2]);
});

it("旧声学缓存把句末引号留在锚点外时仍按同一句界定位", () => {
  const source = segment(0, ["他说：“开始。”", "第二句。"]);
  source.word_times = [
    { offset: 0, until: 1, start_ms: 500, end_ms: 1300 },
    { offset: 7, until: 8, start_ms: 1500, end_ms: 2200 },
  ];
  const parts = transcriptSentences([source], []);
  expect(parts.map((s) => [s.text, s.start_ms, s.timing])).toEqual([
    ["他说：“开始。”", 500, "sentence"],
    ["第二句。", 1500, "sentence"],
  ]);
});

it.each([
  { head: "📈甲。", mark: 2, expected: 4200 },
  { head: "📉甲。乙", mark: 3, expected: 0 },
])("补充平面字符后的句界按码点检查，只跨标点，不跨正文 $head", ({ head, mark, expected }) => {
  const source = segment(0, [head, "后句。"]);
  source.word_times = [{ offset: mark, until: mark + 1, start_ms: 4200, end_ms: 4800 }];
  const sentence = transcriptSentences([source], [])[1];
  expect(sentence?.start_ms).toBe(expected);
  expect(sentence?.timing).toBe(expected ? "sentence" : undefined);
});

it("分数码点不能作为片头或后句发声锚点", () => {
  const source = segment(0, ["甲。", "乙。"]);
  source.word_times = [
    { offset: 0, until: 0.5, start_ms: 600, end_ms: 1000 },
    { offset: 1.5, until: 2, start_ms: 2500, end_ms: 2700 },
  ];
  expect(anchorTime(source)).toBe(0);
  expect(transcriptSentences([source], []).map((item) => item.start_ms)).toEqual([0, 0]);
});
