import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { groupTranscript, transcriptSentences } from "./transcriptGroups";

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
