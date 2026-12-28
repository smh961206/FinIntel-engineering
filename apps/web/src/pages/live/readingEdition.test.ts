import { expect, it } from "vitest";
import type { ApiSchemas } from "../../api/client";
import { first, last } from "../../test/liveWorkbench";
import {
  comparisonSources,
  editionSentence,
  originalSegments,
  translateOffset,
  verifiedEdits,
} from "./readingEdition";
import { transcriptSentences } from "./transcriptGroups";

type Segment = ApiSchemas["TranscriptSegment"];
const edit = {
  start: 1,
  end: 3,
  original: "财静",
  replacement: "财经板块",
  kind: "term" as const,
  attention: false,
  reason: "词库校对",
};
const evidence = { source: "model" as const, edits: [edit], uncertain_terms: [] };
const revised: Segment = {
  ...first,
  corrected_version_id: "v1",
  raw_text: "📈财静。甲。",
  text: "📈财经板块。甲。",
  correction_evidence: evidence,
};

it("在同一分片内按 Unicode 码点重放增删字，双向寻找对应句", () => {
  expect(translateOffset(revised, 4, false)).toBe(6);
  expect(translateOffset(revised, 6, true)).toBe(4);
  expect(translateOffset(revised, 3, true)).toBe(1);
  const lines = transcriptSentences([revised], []);
  const originals = transcriptSentences(originalSegments([revised]), []);
  const sources = new Map([[revised.id, revised]]);
  const second = lines[1];
  const rawSecond = originals[1];
  if (!second || !rawSecond) throw Error("缺第二句");
  expect(second.id).not.toBe(rawSecond.id);
  expect(editionSentence({ line: second, raw: false }, true, originals, sources)).toBe(rawSecond);
  expect(editionSentence({ line: rawSecond, raw: true }, false, lines, sources)).toBe(second);
  const changed = new Map([[revised.id, { ...revised, corrected_version_id: "v2" }]]);
  expect(editionSentence({ line: second, raw: false }, true, originals, changed)).toBeUndefined();
  expect(editionSentence({ line: second, raw: false }, false, lines, changed)).toBeUndefined();
});

it("校对稿删除首句后，第零位映射到原稿第二句，重复同文没有依据时不猜", () => {
  const head = {
    ...revised,
    raw_text: "甲。乙。",
    text: "乙。",
    correction_evidence: {
      ...evidence,
      edits: [{ ...edit, start: 0, end: 2, original: "甲。", replacement: "" }],
    },
  };
  expect(translateOffset(head, 0, true)).toBe(2);
  const selected = transcriptSentences([head], [])[0];
  if (!selected) throw Error("缺校对句");
  const choice = { line: selected, raw: false };
  const without = { ...head, correction_evidence: { ...evidence, edits: [] } };
  for (const item of [head, without]) {
    const originals = transcriptSentences(originalSegments([item]), []);
    expect(editionSentence(choice, true, originals, new Map([[item.id, item]]))).toBe(originals[1]);
  }
  const repeated = { ...without, raw_text: "乙。乙。" };
  const originals = transcriptSentences(originalSegments([repeated]), []);
  const sources = new Map([[repeated.id, repeated]]);
  expect(editionSentence(choice, true, originals, sources)).toBeUndefined();
  expect(editionSentence(choice, true, originals, sources, true)).toBe(originals[0]);
});

it.each([true, false])("整句删除时不把选中状态传给相邻句，分两处删除 %s", (split) => {
  const deletion = { ...edit, start: 0, end: 2, original: "甲。", replacement: "" };
  const item = {
    ...revised,
    raw_text: "甲。乙。",
    text: "乙。",
    correction_evidence: {
      ...evidence,
      edits: split
        ? [
            { ...deletion, end: 1, original: "甲" },
            { ...deletion, start: 1, original: "。" },
          ]
        : [deletion],
    },
  };
  const selected = transcriptSentences(originalSegments([item]), [])[0];
  if (!selected) throw Error("缺首句");
  const target = transcriptSentences([item], []);
  const choice = { line: selected, raw: true };
  const sources = new Map([[item.id, item]]);
  expect(editionSentence(choice, false, target, sources)).toBeUndefined();
  expect(editionSentence(choice, false, target, sources, true)).toBe(target[0]);
});

it("重叠、非整数或正文不符的修改不影响定位，也不显示为核验成功", () => {
  for (const edits of [
    [edit, edit],
    [{ ...edit, start: 1.2 }],
    [{ ...edit, replacement: "别的词" }],
  ]) {
    const row = { ...revised, correction_evidence: { ...evidence, edits } };
    expect(verifiedEdits(row)).toBeUndefined();
    expect(translateOffset(row, 4, false)).toBeUndefined();
  }
});

it("来源缺稿时不拼接前后句，不移动校对断点，未校对分片保留原稿", () => {
  const a = { ...first, corrected_version_id: null, text: "开盘", audio_gap_after: false };
  const b = {
    ...revised,
    id: "middle",
    raw_text: null,
    start_ms: first.end_ms,
    end_ms: last.start_ms,
    sequence_no: 1,
    word_times: [{ offset: 0, until: 1, start_ms: 32000, end_ms: 33000 }],
  };
  const raw = originalSegments([a, b, { ...last, corrected_version_id: null }]);
  expect(raw[1]).toMatchObject({ text: "", word_times: [], reading_breaks: null });
  expect(transcriptSentences(raw, []).map((row) => row.text)).toEqual([a.text, last.text]);
  expect(b.word_times).toHaveLength(1);
});

it("同源多句跨段只解释一次，跨片合句保留每份原稿的依据", () => {
  const a = { ...revised, text: "开始。等", audio_gap_after: false };
  const b = {
    ...revised,
    id: "other",
    text: "待。",
    sequence_no: 1,
    start_ms: first.end_ms,
    end_ms: last.end_ms,
  };
  const paragraphs = transcriptSentences([a, b], []).map((item) => ({
    start_ms: item.start_ms,
    lines: [item],
  }));
  const groups = comparisonSources(
    paragraphs,
    new Map([
      [a.id, a],
      [b.id, b],
    ]),
  );
  expect([...groups.values()]).toEqual([[a], [b]]);
});
