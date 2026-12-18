import { useEffect, useRef, useState, type RefObject } from "react";
import { Download, Maximize2, Minimize2, SlidersHorizontal } from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogDescription,
  DialogTrigger,
} from "../../components/ui/dialog";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { Button } from "../../components/ui/button";
import { downloadReading, type ReadingData } from "./readingExport";
import { offset } from "./playbackTime";
import { remember } from "./preferences";

import { sizes, spacing, type useReading } from "./useReading";
const icon =
  "grid size-7 place-items-center rounded-lg text-muted hover:bg-accent-soft hover:text-accent disabled:opacity-40 [&_svg]:size-4";

function SelectionActions({ root, id }: { root: RefObject<HTMLDivElement | null>; id: string }) {
  const [manual, setManual] = useState<string | null>(null);
  const [selected, setSelected] = useState<{ text: string; quote: string }>();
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
        const stamp = node.dataset.source;
        quotes.push(
          "> " +
            (stamp ? "[" + offset(Number(stamp), true) + "] " : "") +
            text.replaceAll("\n", "\n> "),
        );
      }
      setSelected(
        parts.length
          ? { text: parts.join("\n"), quote: quotes.join("\n") + "\n\n来源 · 直播场次 " + id }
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
          <CopyValue onBlocked={setManual} label="引用" showLabel value={selected.quote} />
        </div>
      )}
    </>
  );
}

export function ReadingTools({
  root,
  reading,
  data,
  failed,
}: {
  root: RefObject<HTMLDivElement | null>;
  reading: ReturnType<typeof useReading>;
  data: ReadingData;
  failed: boolean;
}) {
  const { focus, setFocus, size, setSize, line, setLine } = reading;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  async function save(md: boolean) {
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError(false);
    try {
      await downloadReading(data, md, controller.signal);
    } catch {
      if (!controller.signal.aborted) setError(true);
    } finally {
      if (request.current === controller) setBusy(false);
    }
  }
  const mode = focus ? "退出专注阅读" : "专注阅读";
  const label = "导出" + data.panel;
  return (
    <>
      <SelectionActions root={root} id={data.session.id} />
      <div className="absolute right-2 top-4 flex">
        <Dialog>
          <DialogTrigger className={icon} aria-label="阅读设置" title="阅读设置">
            <SlidersHorizontal />
          </DialogTrigger>
          <DialogContent className="max-w-sm">
            <DialogTitle>阅读设置</DialogTitle>
            <DialogDescription className="my-3 text-sm text-muted">
              逐字稿和时间轴共用，自动保存在本机。
            </DialogDescription>
            {(
              [
                ["字号", sizes, size, setSize, "size"],
                ["行间距", spacing, line, setLine, "line"],
              ] as const
            ).map(([name, choices, value, change, key]) => (
              <label key={name} className="flex items-center justify-between py-2 text-sm">
                {name}
                <select
                  aria-label={name}
                  className="rounded-lg border border-border bg-surface px-3 py-1"
                  value={value}
                  onChange={(e) => {
                    change(Number(e.target.value));
                    remember(key, Number(e.target.value));
                  }}
                >
                  {choices.map((n) => (
                    <option key={n} value={n}>
                      {n}
                      {key === "size" ? " px" : " 倍"}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </DialogContent>
        </Dialog>
        <Dialog
          onOpenChange={() => {
            request.current?.abort();
            setError(false);
          }}
        >
          <DialogTrigger
            disabled={failed || !(data.panel === "逐字稿" ? data.lines : data.topics).length}
            className={icon}
            aria-label={label}
            title={label}
          >
            <Download />
          </DialogTrigger>
          <DialogContent className="max-w-sm">
            <DialogTitle>{label}</DialogTitle>
            <DialogDescription className="my-3 text-sm text-muted">
              包含本场全部已生成内容和已知缺口，不受搜索条件影响。
            </DialogDescription>
            <div className="flex gap-2">
              {["Markdown", "TXT"].map((format) => (
                <Button
                  key={format}
                  disabled={busy}
                  onClick={() => void save(format === "Markdown")}
                >
                  {format}
                </Button>
              ))}
            </div>
            {busy && <p role="status">正在准备全文…</p>}
            {error && <p role="alert">未能获取完整内容，请重试。</p>}
          </DialogContent>
        </Dialog>
        <button
          className={icon}
          title={mode}
          aria-label={mode}
          aria-pressed={focus}
          onClick={() => setFocus(!focus)}
        >
          {focus ? <Minimize2 /> : <Maximize2 />}
        </button>
      </div>
    </>
  );
}
