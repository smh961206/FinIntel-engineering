import { useEffect, useState, type RefObject } from "react";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { offset } from "./playbackTime";

export function SelectionActions({
  root,
  id,
}: {
  root: RefObject<HTMLDivElement | null>;
  id: string;
}) {
  const [manual, setManual] = useState<string | null>(null);
  const [selected, setSelected] = useState<{ text: string; quote: string | null }>();
  useEffect(() => {
    function update() {
      const selection = window.getSelection();
      if (
        !selection?.rangeCount ||
        selection.isCollapsed ||
        !root.current?.contains(selection.getRangeAt(0).commonAncestorContainer)
      ) {
        setSelected(undefined);
        return;
      }
      const range = selection.getRangeAt(0);
      const parts: string[] = [];
      const quotes: string[] = [];
      for (const node of root.current.querySelectorAll<HTMLElement>("[data-source]")) {
        if (!range.intersectsNode(node)) continue;
        const part = range.cloneRange();
        if (!node.contains(range.startContainer)) part.setStart(node, 0);
        if (!node.contains(range.endContainer)) part.setEnd(node, node.childNodes.length);
        const text = part.toString().trim();
        if (!text) continue;
        parts.push(text);
        if (node.closest("[data-transcript-paragraph]")) continue;
        const stamp = node.dataset.source;
        quotes.push(
          "> " +
            (stamp ? "[" + offset(Number(stamp), true) + "] " : "") +
            text.replaceAll("\n", "\n> "),
        );
      }
      setSelected(
        parts.length
          ? {
              text: parts.join("\n"),
              quote:
                quotes.length === parts.length
                  ? quotes.join("\n") + "\n\n来源 · 直播场次 " + id
                  : null,
            }
          : undefined,
      );
    }
    document.addEventListener("selectionchange", update);
    return () => document.removeEventListener("selectionchange", update);
  }, [root, id]);
  return (
    <>
      <ManualCopy text={manual} close={() => setManual(null)} />
      {selected && (
        <div
          onMouseDown={(e) => e.preventDefault()}
          className="absolute inset-x-0 bottom-3 z-20 mx-auto flex w-fit gap-3 rounded-lg border border-border bg-surface p-1 text-xs shadow-lg"
        >
          <CopyValue onBlocked={setManual} label="选文" showLabel value={selected.text} />
          {selected.quote && (
            <CopyValue onBlocked={setManual} label="引用" showLabel value={selected.quote} />
          )}
        </div>
      )}
    </>
  );
}
