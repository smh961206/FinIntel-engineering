import type { ApiSchemas } from "../api/client";
import { changes } from "../lib/textChanges";

type Result = ApiSchemas["TaskResultDetail"];
export type Block = ReturnType<typeof changes>[number] & { reason?: string };

// Python 的原稿坐标按 Unicode 码点计算。整组复核失败时只展示文字差异。
function aligned(before: string[], text: string, edits: Result["edits"]): Block[] | null {
  if (!edits?.length) return null;
  const blocks: Block[] = [];
  let cursor = 0;
  for (const { start, end, original, replacement, reason } of edits) {
    if (
      start == null ||
      end == null ||
      !Number.isSafeInteger(start) ||
      !Number.isSafeInteger(end) ||
      start < cursor ||
      start >= end ||
      end > before.length ||
      before.slice(start, end).join("") !== original ||
      original === replacement
    )
      return null;
    const previous = blocks.at(-1);
    const common = before.slice(cursor, start);
    if (previous) previous.common = common;
    else if (common.length) blocks.push({ old: [], added: [], common });
    blocks.push({ old: Array.from(original), added: Array.from(replacement), common: [], reason });
    cursor = end;
  }
  const last = blocks.at(-1);
  if (!last) return null;
  last.common = before.slice(cursor);
  return blocks.map((b) => b.added.join("") + b.common.join("")).join("") === text ? blocks : null;
}

export function compareCorrection(result: Result) {
  const { source_text: source, text, edits } = result;
  if (source == null || source === text) return null;
  const before = Array.from(source);
  const after = Array.from(text);
  const blocks = aligned(before, text, edits) ?? changes(before, after);
  let left = 0,
    right = 0;
  const differences = [];
  for (const block of blocks) {
    if (block.old.length || block.added.length) differences.push({ block, left, right });
    left += block.old.length + block.common.length;
    right += block.added.length + block.common.length;
  }
  return { blocks, differences, before, after };
}
