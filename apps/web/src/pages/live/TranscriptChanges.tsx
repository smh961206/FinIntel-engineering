import type { ReactNode } from "react";
import type { ApiSchemas } from "../../api/client";
import { verifiedEdits } from "./readingEdition";
import { Badge } from "../../components/ui/badge";

type Segment = ApiSchemas["TranscriptSegment"];
type Edit = ApiSchemas["TranscriptCorrectionEdit"];

const sources = { model: "模型校对", legacy: "历史记录", simulated: "模拟结果" };
const kinds = { punctuation: "标点", term: "术语", asr: "识别纠错", format: "格式" };

// 同一个词可能出现多次。只标出与原稿码点及校对结果都能对应的修改，候选词没有位置。
function highlightOriginal(raw: string, edits: Edit[]) {
  const chars = Array.from(raw);
  const parts: ReactNode[] = [];
  let at = 0;
  for (const { start, end, original } of edits) {
    const unchanged = chars.slice(at, start).join("");
    parts.push(unchanged);
    if (original)
      parts.push(
        <mark
          key={start}
          className="rounded-sm bg-accent-soft text-ink underline decoration-accent underline-offset-2"
        >
          {original}
        </mark>,
      );
    at = end;
  }
  const tail = chars.slice(at).join("");
  return [...parts, tail];
}

function Attention() {
  return <Badge className="mr-1 border-warning/30 bg-warning/10 text-warning">重点核对</Badge>;
}

function Change({ edit }: { edit: Edit }) {
  const { original, replacement, kind, attention, reason } = edit;
  return (
    <li>
      {attention && <Attention />}
      <span className="mr-1 text-xs text-muted">{kinds[kind]}</span>
      {!original && "新增"}
      {!replacement && "删除"}
      {original && <del className="whitespace-pre-wrap text-danger">{original}</del>}
      {original && replacement && <span className="mx-1 text-xs text-muted">改为</span>}
      {replacement && (
        <ins className="whitespace-pre-wrap font-medium text-ink decoration-accent underline-offset-2">
          {replacement}
        </ins>
      )}
      <span className="ml-2 text-secondary">
        <span className="sr-only">修改原因</span>
        {reason}
      </span>
    </li>
  );
}

function Evidence({ line }: { line: Segment }) {
  const { raw_text: raw, correction_evidence: evidence } = line;
  if (!raw?.trim()) return <p data-comparison-source={line.id}>原稿暂不可用，无法对照</p>;
  const edits = verifiedEdits(line);

  return (
    <div data-comparison-source={line.id} className="min-w-0 space-y-1">
      <p className="text-ink">
        <span className="mr-2 text-xs text-muted">原稿</span>
        <span className="whitespace-pre-wrap">{edits ? highlightOriginal(raw, edits) : raw}</span>
      </p>
      {evidence && edits ? (
        <>
          <p className="text-xs text-muted">
            {sources[evidence.source]}
            {!edits.length && <span className="ml-2">本段未修改</span>}
          </p>
          {edits.length > 0 && (
            <ul aria-label="修改明细" className="space-y-1">
              {edits.map((edit, i) => (
                <Change key={i} edit={edit} />
              ))}
            </ul>
          )}
          {evidence.uncertain_terms.length > 0 && (
            <ul aria-label="待核对候选" className="space-y-1">
              {evidence.uncertain_terms.map(({ text, reason, candidates, attention }, i) => (
                <li key={i}>
                  {attention && <Attention />}
                  <span className="mr-1 text-xs text-muted">待核对</span>
                  <span className="font-medium text-ink">{text}</span>
                  <span className="ml-2">{reason}</span>
                  <span className="ml-2 text-xs text-muted">
                    {candidates.length ? "候选词 " + candidates.join("、") : "暂无候选词"}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <p>暂无可核对的修改依据</p>
      )}
    </div>
  );
}

export function TranscriptChanges({ lines }: { lines: readonly Segment[] }) {
  const corrected = lines.filter((line) => line.corrected_version_id);
  if (!corrected.length) return null;
  return (
    <div
      role="group"
      aria-label="修改依据"
      className="mt-2 min-w-0 space-y-2 border-l-2 border-border pl-2.5 text-sm leading-6 text-secondary [overflow-wrap:anywhere]"
    >
      {corrected.map((line) => (
        <Evidence key={line.id} line={line} />
      ))}
    </div>
  );
}
