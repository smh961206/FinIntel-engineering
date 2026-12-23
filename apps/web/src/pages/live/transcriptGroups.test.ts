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
      sentence_ends: sentenceEnds,
      paragraph_ends: endParagraph ? [offset] : [],
      simulated: false,
    },
  };
}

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
