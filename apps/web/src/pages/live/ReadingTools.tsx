import { useEffect, useEffectEvent, useLayoutEffect, useState, type RefObject } from "react";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { offset } from "./playbackTime";

type SelectedSource = {
  node: HTMLElement;
  content: string | null;
  stamp: string | undefined;
};

export function SelectionActions({
  root,
  revision,
  onSelection,
  id,
}: {
  root: RefObject<HTMLDivElement | null>;
  revision: readonly unknown[];
  onSelection: () => void;
  id: string;
}) {
  const [manual, setManual] = useState<string | null>(null);
  const [selected, setSelected] = useState<{
    text: string;
    quote: string | null;
    sources: SelectedSource[];
  }>();

  // 后台修订不一定触发 selectionchange。只核对本次选择涉及的正文，不因直播阶段、
  // 高亮或下一页变化而丢失仍有效的选文。
  useLayoutEffect(() => {
    if (
      selected?.sources.some(
        ({ node, content, stamp }) =>
          !root.current?.contains(node) ||
          node.textContent !== content ||
          node.dataset.source !== stamp,
      )
    )
      setSelected(undefined);
  }, [root, revision, selected]);
  const holdReading = useEffectEvent(onSelection);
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
      const sources: SelectedSource[] = [];
      for (const node of root.current.querySelectorAll<HTMLElement>("[data-source]")) {
        if (!range.intersectsNode(node)) continue;
        const part = range.cloneRange();
        if (!node.contains(range.startContainer)) part.setStart(node, 0);
        if (!node.contains(range.endContainer)) part.setEnd(node, node.childNodes.length);
        const text = part.toString().trim();
        if (!text) continue;
        parts.push(text);
        sources.push({ node, content: node.textContent, stamp: node.dataset.source });
        if (node.closest("[data-transcript-paragraph]")) continue;
        const stamp = node.dataset.source;
        quotes.push(
          "> " +
            (stamp ? "[" + offset(Number(stamp), true) + "] " : "") +
            text.replaceAll("\n", "\n> "),
        );
      }
      // 长按或键盘选文不一定触发滚动。只让当前面板中可复制的正文暂停跟随。
      if (parts.length) holdReading();
      setSelected(
        parts.length
          ? {
              sources,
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
