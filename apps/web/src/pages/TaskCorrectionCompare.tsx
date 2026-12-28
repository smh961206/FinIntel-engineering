import type { ApiSchemas } from "../api/client";
import { CopyValue } from "../components/CopyValue";
import type { Block, compareCorrection } from "./taskCorrectionChanges";

type Result = ApiSchemas["TaskResultDetail"];
export function CorrectionVersions({ result }: { result: Result }) {
  const v = result.correction_versions;
  if (!v) return null;
  const note = {
    human: "当前稿已由人工修改，这里展示本次任务的结果。",
    newer: "已有更新版本，这里展示本次任务的结果。",
    current: "",
    unknown: "当前稿版本未核实。",
  }[v.result_status];
  return (
    <div className="mb-3 space-y-1 text-xs text-secondary">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 tabular-nums">
        {v.source_id && v.source_revision && result.source_text != null ? (
          <span className="inline-flex items-center gap-1" title={v.source_id}>
            输入原稿 V{v.source_revision}
            <CopyValue compact label="输入原稿版本编号" value={v.source_id} />
          </span>
        ) : (
          <span>未核实输入原稿，无法对比</span>
        )}
        <span className="inline-flex items-center gap-1" title={result.version_id ?? undefined}>
          本次校对 V{v.result_revision}
          {result.version_id && (
            <CopyValue compact label="校对结果版本编号" value={result.version_id} />
          )}
        </span>
      </div>
      {note && <p>{note}</p>}
    </div>
  );
}

function Excerpt({
  chars,
  start,
  value,
  original,
}: {
  chars: string[];
  start: number;
  value: string[];
  original: boolean;
}) {
  // 仅截取本句附近文字，不拼接相邻分片或当前稿。
  const end = start + value.length;
  const boundary = /[。！？!?\n]/u;
  let left = start,
    right = end;
  while (left > 0 && start - left < 72 && !boundary.test(chars[left - 1] ?? "")) left--;
  while (right < chars.length && right - end < 72 && !boundary.test(chars[right - 1] ?? ""))
    right++;
  const omittedLeft = left > 0 && !boundary.test(chars[left - 1] ?? "");
  const omittedRight = right < chars.length && !boundary.test(chars[right - 1] ?? "");
  return (
    <div className="min-w-0 space-y-1">
      <p className="text-xs font-medium text-secondary">
        {original ? "原句" : "校对句"}
        {!value.length && (original ? " · 插入位置" : " · 已删除")}
      </p>
      <p className="whitespace-pre-wrap break-words text-[15px] leading-7 text-ink">
        {omittedLeft && "…"}
        {chars.slice(left, start).join("")}
        {original ? (
          <del className="bg-danger/10 text-danger">{value.join("") || "∅"}</del>
        ) : (
          <ins className="bg-success/10 text-success underline underline-offset-4">
            {value.join("") || "∅"}
          </ins>
        )}
        {chars.slice(end, right).join("")}
        {omittedRight && "…"}
      </p>
    </div>
  );
}

export function CorrectionFocus({
  comparison,
  position,
}: {
  comparison: NonNullable<ReturnType<typeof compareCorrection>>;
  position: number;
}) {
  const change = comparison.differences[position];
  if (!change) return null;
  const block: Block = change.block;
  return (
    <section aria-label="当前修改" className="@container rounded-lg border border-border p-3">
      <div className="grid gap-3 @lg:grid-cols-2">
        <Excerpt original chars={comparison.before} start={change.left} value={block.old} />
        <Excerpt
          original={false}
          chars={comparison.after}
          start={change.right}
          value={block.added}
        />
      </div>
      <p className="mt-3 break-words border-t border-border pt-2 text-xs leading-5 text-secondary">
        {block.reason ? <>采纳理由 · {block.reason}</> : "仅按文本对比，未核实此处的采纳理由。"}
      </p>
    </section>
  );
}
