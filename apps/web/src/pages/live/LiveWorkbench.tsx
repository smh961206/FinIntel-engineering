import { Component, useLayoutEffect, useRef, useState } from "react";
import {
  ArrowDown,
  ListTree,
  TextSearch,
  CirclePlay,
  ClockAlert,
  VideoOff,
  Search,
  ChevronUp,
  ChevronDown,
} from "lucide-react";

import { gapLabel, offset } from "./playbackTime";
import { Playback } from "./Playback";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { TextSkeleton } from "../../components/Loading";
import { InlineLoading, Skeleton } from "../../components/ui/skeleton";
import { EmptyState } from "../../components/states";
import { Input } from "../../components/ui/input";
import { cn } from "../../lib/utils";

type Segment = ApiSchemas["TranscriptSegment"];
type Topic = ApiSchemas["TimelineEntry"];

interface Selection {
  topicKey: string;
  anchorId: string | null;
}

function references(topic: Topic, lines: Segment[]) {
  const ids = new Set(topic.anchor_ids);
  const byAnchor = new Map<string, Segment | null>();
  for (const line of lines) {
    if (!ids.has(line.anchor_id) || (topic.part_no !== null && line.part_no !== topic.part_no))
      continue;
    // 不同分片共用同一锚点时，不能猜测该选哪一个。
    byAnchor.set(line.anchor_id, byAnchor.has(line.anchor_id) ? null : line);
  }
  const available: Segment[] = [];
  for (const id of ids) {
    const line = byAnchor.get(id);
    if (line) available.push(line);
  }
  return { available, total: ids.size };
}

const pageLimit = 5;

interface Lookup {
  sessionId: string;
  timelineVersion: string;
  topic: Topic;
  loaded: Set<string>;
  firstPageCount: number;
  cursors: Set<string>;
}

interface Props {
  session: ApiSchemas["LiveSession"];
  segments: readonly Segment[];
  timeline: ApiSchemas["Timeline"] | null | undefined;
  playback?: ApiSchemas["LivePlayback"] | undefined;
  hasMore?: boolean;
  ready?: boolean;
  failures?: Partial<Record<"transcript" | "timeline" | "playback", React.ReactNode>>;
  nextPageFailed?: boolean;
  loading?: { transcript: boolean; timeline: boolean; playback: boolean };
  pagination?: {
    cursor: string | null;
    count: number;
    busy: boolean;
    loadingMore?: boolean;
    failed: boolean;
    load: () => void;
  };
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

interface TranscriptProps {
  panel: React.RefObject<HTMLDivElement | null>;
  onScroll: React.UIEventHandler<HTMLDivElement>;
  reviewFilter: string | null;
  onMissing: (id: string) => void;
  children: React.ReactNode;
}

type ReadingPosition = { row: Element; offset: number } | null;

// 只有 DOM 更新前才能测得旧稿的位置。复用同一分片节点，不按估算行高或时间定位。
class TranscriptPanel extends Component<TranscriptProps> {
  override getSnapshotBeforeUpdate(previous: TranscriptProps): ReadingPosition {
    const { reviewFilter, panel } = this.props;
    const node = panel.current;
    if (reviewFilter === null || reviewFilter !== previous.reviewFilter || !node?.clientHeight)
      return null;
    const top = node.getBoundingClientRect().top;
    let left = 0;
    let right = node.children.length;
    while (left < right) {
      const mid = Math.floor((left + right) / 2);
      const child = node.children.item(mid);
      if (!child) return null;
      if (child.getBoundingClientRect().bottom <= top) left = mid + 1;
      else right = mid;
    }
    const row = node.children.item(left);
    if (!row?.matches("article")) return null;
    return { row, offset: row.getBoundingClientRect().top - top };
  }

  override componentDidUpdate(_prev: TranscriptProps, _state: unknown, position: ReadingPosition) {
    const panel = this.props.panel.current;
    if (!position || !panel?.clientHeight) return;
    if (!panel.contains(position.row)) {
      const id = position.row.getAttribute("data-segment-id");
      if (id) this.props.onMissing(id);
      return;
    }
    const offset = position.row.getBoundingClientRect().top - panel.getBoundingClientRect().top;
    if (offset !== position.offset) panel.scrollTop += offset - position.offset;
  }

  override render() {
    return (
      <div
        ref={this.props.panel}
        onScroll={this.props.onScroll}
        tabIndex={0}
        aria-label="逐字稿分片"
        className="max-h-[55vh] overflow-y-auto p-3 text-sm empty:hidden"
      >
        {this.props.children}
      </div>
    );
  }
}

export function LiveWorkbench({
  playback,
  session,
  segments,
  timeline,
  hasMore = false,
  ready = false,
  loading,
  failures,
  nextPageFailed,
  pagination,
}: Props) {
  const lines = [...new Map(segments.map((line) => [line.id, line])).values()].sort(
    (a, b) => a.start_ms - b.start_ms || a.sequence_no - b.sequence_no,
  );
  const current = timeline?.content_id === session.content_id ? timeline : undefined;
  const topics = [...(current?.entries ?? [])].sort((a, b) => a.position - b.position);
  const [read, setRead] = useState<Set<string> | null>(null);
  const [request, setRequest] = useState<{ ms: number | null; revision: number; reveal?: boolean }>(
    {
      ms: null,
      revision: 0,
    },
  );
  function seek(ms: number | null, reveal = false) {
    setRequest((old) => ({ ms, revision: old.revision + 1, reveal }));
  }
  const [panelName, setPanelName] = useState("逐字稿");
  const [search, setSearch] = useState("");
  const [resultId, setResultId] = useState<string | null>(null);
  const [selected, setSelected] = useState<Selection | null>(null);
  const [lookup, setLookup] = useState<Lookup | null>(null);
  const [notice, setNotice] = useState("");
  const [missingRow, setMissingRow] = useState<string | null>(null);
  // 原行重新出现即结束本次提示，避免它以后在别处消失时再次误报。
  if (missingRow && lines.some((line) => line.id === missingRow)) setMissingRow(null);
  const transcript = useRef<HTMLDivElement>(null);
  const chronology = useRef<HTMLDivElement>(null);
  const target = useRef<HTMLElement>(null);
  const keyword = search.trim();
  const visible = keyword
    ? lines.filter((line) => line.text.toLowerCase().includes(keyword.toLowerCase()))
    : lines;
  const resultIndex = keyword
    ? Math.max(
        0,
        visible.findIndex((line) => line.id === resultId),
      )
    : -1;
  const result = visible[resultIndex];
  const player = useRef<HTMLDivElement>(null);
  const active = topics.find((topic) => topic.entry_key === selected?.topicKey);
  const { available, total } = active ? references(active, lines) : { available: [], total: 0 };
  const index = available.findIndex((line) => line.anchor_id === selected?.anchorId);
  const match = available[index];

  function changeSearch(value: string) {
    pause();
    stopLookup();
    setMissingRow(null);
    setSearch(value);
    setSelected(null);
    setResultId(null);
  }

  function moveResult(delta: number) {
    if (!visible.length) return;
    const line = visible[(resultIndex + delta + visible.length) % visible.length];
    if (line) setResultId(line.id);
  }

  function showPlayback(ms: number) {
    pause();
    seek(ms, true);
  }

  function pause() {
    if (!read) setRead(new Set(lines.map((line) => line.id)));
  }

  function stopLookup(message = "") {
    setLookup(null);
    setNotice(message);
  }

  function locate(topic: Topic, line?: Segment) {
    setMissingRow(null);
    stopLookup();
    pause();
    setSearch("");
    seek(line?.start_ms ?? topic.start_ms);
    setSelected({ topicKey: topic.entry_key, anchorId: line?.anchor_id ?? null });
    setPanelName("逐字稿");
  }

  // 只在新的分页结果已经渲染后决定是否定位。旧请求仍可填充缓存。
  useLayoutEffect(() => {
    if (!lookup || !pagination) return;
    if (
      lookup.sessionId !== session.id ||
      lookup.timelineVersion !== current?.version_id ||
      lookup.topic !== active
    ) {
      stopLookup("时间轴已更新，已停止查找。");
      return;
    }
    if (pagination.failed) {
      stopLookup("逐字稿读取失败，已停止查找。");
      return;
    }
    if (pagination.busy) return;
    const pages = pagination.count - lookup.firstPageCount;
    if (pages !== lookup.cursors.size) {
      if (pages < 0 || pages > lookup.cursors.size) stopLookup("分页已变化，已停止查找。");
      return;
    }
    const found = available.find((line) => !lookup.loaded.has(line.anchor_id));
    if (found) {
      stopLookup();
      setMissingRow(null);
      seek(found.start_ms);
      setSelected({ topicKey: active.entry_key, anchorId: found.anchor_id });
      return;
    }
    if (!pagination.cursor || lookup.cursors.has(pagination.cursor)) {
      stopLookup("未找到其他可定位的引用。");
      return;
    }
    if (pages >= pageLimit) {
      stopLookup(`已查找 ${pageLimit} 页，可继续查找。`);
      return;
    }
    setLookup({ ...lookup, cursors: new Set(lookup.cursors).add(pagination.cursor) });
    pagination.load();
  }, [lookup, pagination, session.id, current?.version_id, active, available]);

  const unseen = read ? lines.filter((line) => !read.has(line.id)).length : 0;

  function follow() {
    seek(null);
    setMissingRow(null);
    stopLookup();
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
    // 仅响应显式定位，分页补载和时间轴修订不移动阅读位置。
  }, [selected]);

  useLayoutEffect(() => {
    if (request.reveal) player.current?.scrollIntoView({ block: "nearest" });
  }, [request]);
  useLayoutEffect(() => {
    if (keyword) target.current?.scrollIntoView({ block: "nearest" });
  }, [keyword, resultId]);

  // 回看中的空快照仍需展示原分片消失提示和返回操作。
  if (
    ready &&
    !read &&
    !hasMore &&
    !lines.length &&
    !topics.length &&
    current?.missing_ranges.length === 0 &&
    !playback?.live &&
    playback?.items.length === 0
  ) {
    return (
      <div className="surface-panel">
        <Playback
          playback={playback}
          timeline={timeline}
          start={null}
          onReview={pause}
          onLive={follow}
          recording={session.recording_state === "RECORDING"}
        />
        <EmptyState
          title="暂无可回看的内容"
          description="本场还没有已封存的录像、逐字稿或主题时间轴。"
        />
      </div>
    );
  }
  return (
    <div className="space-y-3">
      {loading?.playback && (
        <div className="surface-panel flex items-center px-4 py-3">
          <span role="status" className="inline-flex items-center gap-2 text-sm text-secondary">
            <Skeleton className="size-4" />
            正在读取录像索引
          </span>
        </div>
      )}
      {!playback && failures?.playback && (
        <section aria-label="录像索引" className="surface-panel p-4">
          <h2 className="mb-3 font-semibold">媒体回放</h2>
          {failures.playback}
        </section>
      )}
      {playback && (
        <div ref={player} className="scroll-my-3">
          <Playback
            indexFailure={failures?.playback}
            key={request.revision}
            playback={playback}
            timeline={timeline}
            start={request.ms}
            onReview={pause}
            onLive={follow}
            recording={session.recording_state === "RECORDING"}
          />
        </div>
      )}
      <div className="flex min-h-8 flex-wrap items-center gap-x-3 gap-y-1 text-sm empty:hidden">
        {loading?.transcript ? (
          <InlineLoading className="text-xs" label="正在读取逐字稿" />
        ) : pagination?.failed && !lines.length ? null : (
          <span className="inline-flex items-center gap-2 text-xs text-secondary" role="status">
            <span
              aria-hidden
              className={cn("size-2 rounded-full", read ? "bg-warning" : "bg-accent")}
            />
            {read
              ? `回看中 · 新增 ${unseen} 段`
              : hasMore
                ? "跟随已加载内容"
                : session.ended_at
                  ? "已到本场末尾"
                  : "跟随最新内容"}
          </span>
        )}
        {read && (
          <Button variant="primary" size="compact" onClick={follow}>
            <ArrowDown aria-hidden />
            {session.ended_at || hasMore ? "返回已加载末尾" : "返回实时位置"}
          </Button>
        )}
      </div>
      <div
        role="group"
        aria-label="切换工作区"
        className="grid grid-cols-3 gap-1 rounded-lg bg-surface-muted p-1 lg:hidden"
      >
        {["逐字稿", "时间轴", "缺口与回放"].map((name) => (
          <Button
            key={name}
            size="compact"
            variant="ghost"
            className="px-1 aria-pressed:bg-surface aria-pressed:text-accent aria-pressed:shadow-sm"
            aria-pressed={panelName === name}
            onClick={() => {
              stopLookup();
              setPanelName(name);
            }}
          >
            {name}
            {((name === "逐字稿" && failures?.transcript) ||
              (name === "时间轴" && failures?.timeline)) && (
              <span className="size-1.5 rounded-full bg-warning">
                <span className="sr-only">加载异常</span>
              </span>
            )}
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
              {!loading?.transcript && !(pagination?.failed && !lines.length) && (
                <span className="text-xs font-normal text-secondary">
                  {visible.length} / {lines.length} 段
                </span>
              )}
            </h2>
            <div className="relative">
              <Search aria-hidden className="absolute left-3 top-2.5 size-4 text-muted" />
              <Input
                disabled={!!failures?.transcript && !lines.length}
                type="search"
                aria-label="搜索已加载逐字稿"
                placeholder="搜索已加载逐字稿"
                className="pl-9"
                value={search}
                onChange={(event) => changeSearch(event.target.value)}
                onKeyDown={(event) => {
                  if (event.nativeEvent.isComposing || !keyword) return;
                  if (event.key === "Escape") {
                    event.preventDefault();
                    changeSearch("");
                  }
                  if (event.key === "Enter") {
                    event.preventDefault();
                    moveResult(event.shiftKey ? -1 : 1);
                  }
                }}
              />
            </div>
            {keyword && result && (
              <div className="flex items-center gap-1">
                <span role="status" className="mr-auto text-xs tabular-nums text-secondary">
                  匹配 {resultIndex + 1} / {visible.length} 段
                </span>
                <Button
                  size="iconCompact"
                  variant="ghost"
                  aria-label="上一处匹配"
                  title="上一处匹配（Shift + Enter）"
                  disabled={visible.length < 2}
                  onClick={() => moveResult(-1)}
                >
                  <ChevronUp aria-hidden />
                </Button>
                <Button
                  size="iconCompact"
                  variant="ghost"
                  aria-label="下一处匹配"
                  title="下一处匹配（Enter）"
                  disabled={visible.length < 2}
                  onClick={() => moveResult(1)}
                >
                  <ChevronDown aria-hidden />
                </Button>
              </div>
            )}
            {selected && (
              <div className="space-y-2 text-sm text-secondary">
                <p role="status" className="min-h-10 max-sm:min-h-15">
                  {loading?.transcript
                    ? "正在读取引用分片…"
                    : !active
                      ? "当前时间轴中找不到所选主题，请重新选择。"
                      : !total
                        ? "该主题没有文字引用。"
                        : !available.length
                          ? `已加载分片中没有对应的文字锚点，或引用不唯一。${hasMore ? "可加载更多逐字稿后重试。" : ""}`
                          : !match
                            ? "引用已更新，请重新定位。"
                            : `已定位第 ${index + 1} / ${available.length} 条可用引用`}
                </p>
                {lookup ? (
                  <div className="flex flex-wrap items-center gap-2">
                    <InlineLoading className="text-xs" label="正在跨页查找" />
                    <Button size="compact" onClick={() => stopLookup("已停止查找。")}>
                      停止查找
                    </Button>
                  </div>
                ) : active && current && total > available.length && pagination?.cursor ? (
                  <Button
                    size="compact"
                    disabled={pagination.busy || pagination.failed}
                    onClick={() => {
                      setNotice("");
                      setLookup({
                        sessionId: session.id,
                        timelineVersion: current.version_id,
                        topic: active,
                        loaded: new Set(available.map((line) => line.anchor_id)),
                        firstPageCount: pagination.count,
                        cursors: new Set(),
                      });
                    }}
                  >
                    跨页查找引用
                  </Button>
                ) : null}
                {notice && <p role="status">{notice}</p>}
                {active && available.length > 0 && (
                  <div className="flex flex-wrap items-center gap-2">
                    {match && available.length > 1 && (
                      <Button
                        size="compact"
                        disabled={index === 0}
                        onClick={() => locate(active, available[index - 1])}
                      >
                        上一条引用
                      </Button>
                    )}
                    <Button size="compact" onClick={() => locate(active, match ?? available[0])}>
                      重新定位
                    </Button>
                    {match && available.length > 1 && (
                      <Button
                        size="compact"
                        disabled={index === available.length - 1}
                        onClick={() => locate(active, available[index + 1])}
                      >
                        下一条引用
                      </Button>
                    )}
                    {total > available.length && (
                      <span>另有 {total - available.length} 条引用暂不可定位</span>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
          {failures?.transcript && !nextPageFailed && (
            <div className="p-4">{failures.transcript}</div>
          )}
          {read && missingRow && (
            <p role="status" className="px-4 pt-3 text-sm text-secondary">
              原回看分片不在当前逐字稿中。请重新选择阅读位置，或使用上方的返回按钮。
            </p>
          )}
          <TranscriptPanel
            panel={transcript}
            onMissing={setMissingRow}
            onScroll={reviewScroll}
            reviewFilter={read ? keyword : null}
          >
            {loading?.transcript ? (
              <TextSkeleton label="正在加载分片" />
            ) : pagination?.failed && !lines.length ? null : (
              !visible.length && (
                <p className="p-3 text-secondary">
                  {keyword ? "没有匹配的分片" : "尚无可显示的逐字稿"}
                </p>
              )
            )}
            {visible.map((line) => (
              <article
                key={line.id}
                data-segment-id={line.id}
                ref={line === (result ?? match) ? target : null}
                aria-current={line === (result ?? match)}
                className={cn(
                  "rounded-md p-3",
                  line === (result ?? match) && "bg-accent-soft ring-1 ring-inset ring-accent/20",
                )}
              >
                <p className="mb-1 text-xs tabular-nums text-secondary">
                  {playback?.items.length || playback?.live ? (
                    <button
                      type="button"
                      className="inline-flex items-center gap-1.5 text-accent hover:underline"
                      onClick={() => showPlayback(line.start_ms)}
                      aria-label={`定位录像 ${offset(line.start_ms)}`}
                    >
                      <CirclePlay aria-hidden className="size-3.5" />
                      {offset(line.start_ms)} – {offset(line.end_ms)}
                    </button>
                  ) : (
                    <>
                      {offset(line.start_ms)} – {offset(line.end_ms)}
                    </>
                  )}
                </p>
                <p className="whitespace-pre-wrap break-words leading-6">
                  {highlight(line.text, keyword)}
                </p>
              </article>
            ))}
          </TranscriptPanel>
          {nextPageFailed && failures?.transcript && (
            <div className="border-t border-border p-3">{failures.transcript}</div>
          )}
          {hasMore && pagination && !pagination.failed && (
            <div className="border-t border-border p-2">
              <Button
                className="w-full"
                variant="ghost"
                disabled={pagination.busy || !!lookup}
                loading={pagination.loadingMore ?? pagination.busy}
                loadingLabel="加载中"
                onClick={pagination.load}
              >
                加载更多逐字稿
              </Button>
            </div>
          )}
        </section>
        <section
          className={cn("surface-panel min-w-0", panelName !== "时间轴" && "max-lg:hidden")}
          aria-label="主题时间轴"
        >
          <h2 className="flex items-center gap-2 border-b border-border p-4 font-semibold">
            <ListTree className="size-4 text-accent" aria-hidden />
            主题时间轴
            {current && (
              <span className="text-xs font-normal text-secondary">{topics.length} 个主题</span>
            )}
          </h2>
          {failures?.timeline && <div className="p-4">{failures.timeline}</div>}
          <div
            ref={chronology}
            onScroll={reviewScroll}
            tabIndex={0}
            className="max-h-[60vh] space-y-2 overflow-y-auto p-4 empty:hidden"
          >
            {loading?.timeline ? (
              <TextSkeleton label="正在读取时间轴" />
            ) : (
              !failures?.timeline &&
              !topics.length && (
                <p className="text-sm text-secondary">
                  {current ? "暂无主题" : timeline === null ? "时间轴尚未生成" : "时间轴数据不可用"}
                </p>
              )
            )}
            {topics.map((topic) => (
              <button
                key={topic.entry_key}
                type="button"
                aria-pressed={topic === active}
                className="relative block w-full break-words rounded-md p-3 pl-7 text-left before:absolute before:left-2 before:top-[1.2rem] before:size-2 before:rounded-full before:bg-accent/40 hover:bg-surface-muted aria-pressed:bg-accent-soft aria-pressed:before:bg-accent"
                onClick={() => locate(topic, references(topic, lines).available[0])}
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
          <h2 className="flex items-center gap-2 font-semibold">
            <ClockAlert aria-hidden className="size-4 text-accent" />
            时间轴缺口
          </h2>
          {loading?.timeline ? (
            <Skeleton className="w-4/5" />
          ) : !current && failures?.timeline ? (
            <p className="text-secondary">等待时间轴恢复</p>
          ) : !current ? (
            <p className="text-secondary">
              {timeline === null ? "时间轴生成后可查看缺口" : "缺口信息不可用"}
            </p>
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
          <h2 className="flex items-center gap-2 border-t border-border pt-4 font-semibold">
            <VideoOff aria-hidden className="size-4 text-accent" />
            录像缺口
          </h2>
          {loading?.playback ? (
            <Skeleton className="w-3/5" />
          ) : !playback && failures?.playback ? (
            <p className="text-secondary">等待录像索引恢复</p>
          ) : !playback ? (
            <p className="text-secondary">录像索引不可用，仅支持文字定位。</p>
          ) : !playback.items.some((item) => item.kind !== "VIDEO") ? (
            <p className="text-secondary">
              {playback.items.length || playback.live ? "未标记录像缺口" : "暂无已封存录像"}
            </p>
          ) : (
            <div className="max-h-60 space-y-2 overflow-y-auto">
              {playback.items
                .filter((item) => item.kind !== "VIDEO")
                .map((span) => (
                  <button
                    type="button"
                    key={span.start_ms}
                    className="block w-full rounded-md bg-surface-muted p-2 text-left text-xs hover:text-accent"
                    onClick={() => showPlayback(span.start_ms)}
                  >
                    {gapLabel(span)}
                    {span.gap_precision === "WALL_CLOCK_ESTIMATE" && "（估算）"} ·{" "}
                    {offset(span.start_ms, true)} –{" "}
                    {span.end_ms === null ? "尚未恢复" : offset(span.end_ms, true)}
                  </button>
                ))}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}
