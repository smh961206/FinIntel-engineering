import { useLayoutEffect, useRef, useState } from "react";
import { ArrowDown, ListTree, TextSearch } from "lucide-react";

import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { cn } from "../../lib/utils";

type Segment = ApiSchemas["TranscriptSegment"];
type Topic = ApiSchemas["TimelineEntry"];

interface Props {
  session: ApiSchemas["LiveSession"];
  segments: readonly Segment[];
  timeline: ApiSchemas["Timeline"] | undefined;
  hasMore?: boolean;
}

function offset(ms: number) {
  if (!Number.isFinite(ms) || ms < 0) return "时间未知";
  const seconds = Math.floor(ms / 1000);
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((value) => String(value).padStart(2, "0"))
    .join(":");
}

function highlight(text: string, keyword: string) {
  if (!keyword) return text;
  const escaped = keyword.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return text.split(new RegExp(`(${escaped})`, "iu")).map((part, index) =>
    index % 2 === 1 ? (
      <mark key={index} className="bg-accent/20 text-ink">
        {part}
      </mark>
    ) : (
      part
    ),
  );
}

export function LiveWorkbench({ session, segments, timeline, hasMore = false }: Props) {
  const lines = [...new Map(segments.map((line) => [line.id, line])).values()].sort(
    (a, b) => a.start_ms - b.start_ms || a.sequence_no - b.sequence_no,
  );
  const current = timeline?.content_id === session.content_id ? timeline : undefined;
  const topics = [...(current?.entries ?? [])].sort((a, b) => a.position - b.position);
  const [read, setRead] = useState<Set<string> | null>(null);
  const [panelName, setPanelName] = useState("逐字稿");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState<Topic | null>(null);
  const transcript = useRef<HTMLDivElement>(null);
  const chronology = useRef<HTMLDivElement>(null);
  const target = useRef<HTMLElement>(null);
  const keyword = search.trim();
  const visible = keyword
    ? lines.filter((line) => line.text.toLowerCase().includes(keyword.toLowerCase()))
    : lines;
  const active = topics.find((topic) => topic.entry_key === selected?.entry_key);
  const match =
    active &&
    lines.find(
      (line) =>
        active.anchor_ids.includes(line.anchor_id) &&
        (active.part_no === null || active.part_no === line.part_no),
    );
  const unseen = read ? lines.filter((line) => !read.has(line.id)).length : 0;

  function pause() {
    if (!read) setRead(new Set(lines.map((line) => line.id)));
  }
  function follow() {
    setSelected(null);
    setSearch("");
    setRead(null);
  }
  function reviewScroll({ currentTarget: panel }: React.UIEvent<HTMLDivElement>) {
    if (panel.scrollHeight - panel.scrollTop - panel.clientHeight > 24) pause();
  }

  useLayoutEffect(() => {
    if (read) return;
    for (const panel of [transcript.current, chronology.current]) {
      if (panel) panel.scrollTop = panel.scrollHeight;
    }
  }, [read, segments, current, panelName]);

  useLayoutEffect(() => {
    if (selected && target.current) target.current.scrollIntoView({ block: "nearest" });
  }, [selected, match?.id]);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <span className="text-secondary" role="status">
          {read ? `回看中 · 新增 ${unseen} 段` : hasMore ? "跟随已加载内容" : "跟随最新内容"}
        </span>
        {read && (
          <Button variant="primary" size="compact" onClick={follow}>
            <ArrowDown aria-hidden />
            {session.ended_at || hasMore ? "返回已加载末尾" : "返回实时位置"}
          </Button>
        )}
      </div>
      <div role="group" aria-label="切换工作区" className="flex flex-wrap gap-2 lg:hidden">
        {["逐字稿", "时间轴", "缺口与回放"].map((name) => (
          <Button
            key={name}
            size="compact"
            variant={panelName === name ? "primary" : "secondary"}
            aria-pressed={panelName === name}
            onClick={() => setPanelName(name)}
          >
            {name}
          </Button>
        ))}
      </div>
      <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,4fr)] xl:grid-cols-[minmax(0,3fr)_minmax(0,4fr)_minmax(0,2fr)]">
        <section
          className={cn("surface-panel min-w-0", panelName !== "逐字稿" && "max-lg:hidden")}
          aria-label="逐字稿"
        >
          <div className="space-y-3 border-b border-border p-4">
            <h2 className="flex items-center gap-2 font-semibold">
              <TextSearch className="size-4 text-accent" aria-hidden />
              逐字稿{" "}
              <span className="text-xs font-normal text-secondary">
                {visible.length} / {lines.length} 段
              </span>
            </h2>
            <Input
              type="search"
              aria-label="搜索已加载逐字稿"
              placeholder="搜索已加载逐字稿"
              value={search}
              onChange={(e) => {
                pause();
                setSearch(e.target.value);
                setSelected(null);
              }}
            />
            {selected && !match && (
              <p role="status" className="text-sm text-secondary">
                已加载分片中没有对应的文字锚点。
              </p>
            )}
          </div>
          <div
            ref={transcript}
            onScroll={reviewScroll}
            tabIndex={0}
            aria-label="逐字稿分片"
            className="max-h-[55vh] overflow-y-auto p-3 text-sm"
          >
            {!visible.length && (
              <p className="p-3 text-secondary">
                {keyword ? "没有匹配的分片" : "尚无可显示的逐字稿"}
              </p>
            )}
            {visible.map((line) => (
              <article
                key={line.id}
                ref={line === match ? target : null}
                aria-current={line === match}
                className={cn("rounded-md p-3", line === match && "bg-accent/10")}
              >
                <p className="mb-1 text-xs tabular-nums text-secondary">
                  {offset(line.start_ms)} – {offset(line.end_ms)}
                </p>
                <p className="whitespace-pre-wrap break-words leading-6">
                  {highlight(line.text, keyword)}
                </p>
              </article>
            ))}
          </div>
        </section>
        <section
          className={cn("surface-panel min-w-0", panelName !== "时间轴" && "max-lg:hidden")}
          aria-label="主题时间轴"
        >
          <h2 className="flex items-center gap-2 border-b border-border p-4 font-semibold">
            <ListTree className="size-4 text-accent" aria-hidden />
            主题时间轴
          </h2>
          <div
            ref={chronology}
            onScroll={reviewScroll}
            tabIndex={0}
            className="max-h-[60vh] space-y-2 overflow-y-auto p-4"
          >
            {!topics.length && (
              <p className="text-sm text-secondary">{current ? "暂无主题" : "时间轴数据不可用"}</p>
            )}
            {topics.map((topic) => (
              <button
                key={topic.entry_key}
                type="button"
                aria-pressed={topic === active}
                className="block w-full break-words rounded-r-md border-l-2 border-border p-3 text-left hover:bg-surface-muted aria-pressed:border-accent aria-pressed:bg-accent/10"
                onClick={() => {
                  pause();
                  setSearch("");
                  setSelected({ ...topic });
                  setPanelName("逐字稿");
                }}
              >
                <span className="text-xs tabular-nums text-secondary">
                  {topic.start_ms === null ? "时间未知" : offset(topic.start_ms)}
                  {topic.end_ms !== null && ` – ${offset(topic.end_ms)}`}
                </span>
                <strong className="my-1 block font-semibold">{topic.heading}</strong>
                <span className="text-sm leading-6 text-secondary">{topic.summary}</span>
              </button>
            ))}
          </div>
        </section>
        <aside
          className={cn(
            "surface-panel min-w-0 space-y-4 p-4 text-sm lg:col-span-2 xl:col-span-1",
            panelName !== "缺口与回放" && "max-lg:hidden",
          )}
        >
          <h2 className="font-semibold">时间轴缺口</h2>
          {!current ? (
            <p className="text-secondary">缺口信息不可用</p>
          ) : current.missing_ranges.length === 0 ? (
            <p className="text-secondary">当前版本未标记缺口</p>
          ) : (
            current.missing_ranges.map((gap, index) => (
              <div key={index} className="break-words border-l-2 border-danger/60 pl-3">
                <p className="text-xs tabular-nums">
                  {offset(gap.start_ms)} – {offset(gap.end_ms)}
                </p>
                <p className="mt-1 text-secondary">{gap.reason}</p>
              </div>
            ))
          )}
          <h2 className="border-t border-border pt-4 font-semibold">媒体回放</h2>
          <p className="text-secondary">尚未接入可验证的媒体时间映射，仅支持文字定位。</p>
        </aside>
      </div>
    </div>
  );
}
