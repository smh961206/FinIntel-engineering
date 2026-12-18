import { Component, useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  ListTree,
  AudioLines,
  Search,
  ChevronUp,
  ChevronDown,
  ArrowRight,
  X,
  type LucideIcon,
} from "lucide-react";

import { documentGaps, withGaps } from "./InlineGaps";
import { TimelineRow, TranscriptRow } from "./ReadingItems";
import { Playback } from "./Playback";
import type { ApiSchemas } from "../../api/client";
import { Button } from "../../components/ui/button";
import { TextSkeleton } from "../../components/Loading";
import { InlineLoading, Skeleton } from "../../components/ui/skeleton";
import { CopyValue } from "../../components/CopyValue";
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

function ReadingPlaceholder({
  icon: Icon,
  title,
  description,
  children,
}: {
  icon: LucideIcon;
  title: string;
  description?: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="flex min-h-full flex-col items-center justify-center gap-3 px-3 py-4 text-center">
      <div aria-hidden className="relative mb-1 grid h-14 w-24 place-items-center text-accent">
        <span className="absolute inset-x-5 inset-y-1 -rotate-12 rounded-xl bg-accent/10" />
        <span className="relative grid h-12 w-14 place-items-center rounded-xl border border-accent/20 bg-gradient-to-tr from-accent-soft to-surface shadow-sm">
          <Icon className="size-6" strokeWidth={1.6} />
        </span>
        <span className="absolute top-1 right-1 size-1.5 rounded-full bg-accent/30" />
        <span className="absolute bottom-2 left-1 size-1 rounded-full bg-accent/40" />
      </div>
      <div>
        <h3 className="text-sm font-semibold text-ink">{title}</h3>
        {description && (
          <p className="mt-1.5 max-w-64 text-xs leading-5 text-muted">{description}</p>
        )}
      </div>
      {children}
    </div>
  );
}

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

function covers(row: Pick<Topic, "start_ms" | "end_ms">, ms: number | null) {
  return (
    ms !== null &&
    row.start_ms !== null &&
    row.end_ms !== null &&
    row.start_ms <= ms &&
    ms < row.end_ms
  );
}

// 播放器索引按会话时间排列。长场次逐行定位时避免反复从头扫描录像。
function hasVideoAt(playback: Props["playback"], ms: number | null) {
  if (!playback || ms === null) return false;
  if (playback.live && covers(playback.live, ms)) return true;
  let left = 0;
  let right = playback.items.length;
  while (left < right) {
    const mid = Math.floor((left + right) / 2);
    const span = playback.items[mid];
    if (!span) return false;
    if (ms < span.start_ms) right = mid;
    else if (span.end_ms !== null && ms >= span.end_ms) left = mid + 1;
    else return span.kind === "VIDEO" && !!span.segment_id && span.end_ms !== null;
  }
  return false;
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
    // 只跟踪真实分片，忽略穿插的缺口提示。
    const articles = node.getElementsByTagName("article");
    let right = articles.length;
    while (left < right) {
      const mid = Math.floor((left + right) / 2);
      const child = articles.item(mid);
      if (!child) return null;
      if (child.getBoundingClientRect().bottom <= top) left = mid + 1;
      else right = mid;
    }
    const row = articles.item(left);
    if (!row) return null;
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
        className="app-scrollbar min-h-36 flex-1 overflow-y-auto px-3 pb-3 text-sm empty:hidden focus-visible:-outline-offset-2"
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
  loading,
  failures,
  nextPageFailed,
  pagination,
}: Props) {
  const lines = useMemo(
    () =>
      [...new Map(segments.map((line) => [line.id, line])).values()].sort(
        (a, b) => a.start_ms - b.start_ms || a.sequence_no - b.sequence_no,
      ),
    [segments],
  );
  const current = timeline?.content_id === session.content_id ? timeline : undefined;
  const gaps = documentGaps(current, playback);
  const topics = useMemo(
    () => [...(current?.entries ?? [])].sort((a, b) => a.position - b.position),
    [current],
  );
  // 仅在跨过分片或主题边界时刷新正文，不跟随每次播放器时钟更新重绘。
  const [playingLine, setPlayingLine] = useState<string | undefined>();
  const [playingTopic, setPlayingTopic] = useState<string | undefined>();
  const [replaying, setReplaying] = useState(false);
  const browsing = useRef(false);
  const autoScroll = useRef<{ panel: HTMLDivElement; top: number } | null>(null);
  const trackPosition = useCallback(
    (ms: number | null, playing: boolean) => {
      setReplaying(playing);
      setPlayingLine(lines.find((line) => covers(line, ms))?.id);
      setPlayingTopic(topics.find((topic) => covers(topic, ms))?.entry_key);
    },
    [lines, topics],
  );
  const [read, setRead] = useState<Set<string> | null>(null);
  const [request, setRequest] = useState<{ ms: number | null; revision: number; reveal?: boolean }>(
    {
      ms: null,
      revision: 0,
    },
  );
  const seek = useCallback(
    (ms: number, reveal = false) => {
      if (!hasVideoAt(playback, ms)) return;
      browsing.current = false;
      setRequest((old) => ({ ms, revision: old.revision + 1, reveal }));
    },
    [playback],
  );
  const [panelName, setPanelName] = useState<"逐字稿" | "时间轴">("逐字稿");
  const transcriptTab = useRef<HTMLButtonElement>(null);
  const timelineTab = useRef<HTMLButtonElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);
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

  function switchPanel(name: typeof panelName) {
    stopLookup();
    setPanelName(name);
    const tab = name === "逐字稿" ? transcriptTab : timelineTab;
    tab.current?.focus({ preventScroll: true });
  }

  function changeSearch(value: string) {
    pause();
    browsing.current = true;
    stopLookup();
    setMissingRow(null);
    setSearch(value);
    setSelected(null);
    setResultId(null);
  }

  function clearSearch() {
    changeSearch("");
    searchInput.current?.focus();
  }

  function moveResult(delta: number) {
    if (!visible.length) return;
    const line = visible[(resultIndex + delta + visible.length) % visible.length];
    if (line) setResultId(line.id);
  }

  function showPlayback(ms: number) {
    stopLookup();
    setSelected(null);
    pause();
    seek(ms, true);
  }

  function pause(reason?: "seek") {
    if (reason === "seek") browsing.current = false;
    if (!read) setRead(new Set(lines.map((line) => line.id)));
  }

  function stopLookup(message = "") {
    setLookup(null);
    setNotice(message);
  }

  function locate(topic: Topic, line?: Segment) {
    setMissingRow(null);
    pause();
    setSearch("");
    const ms = line?.start_ms ?? topic.start_ms;
    if (ms !== null) seek(ms);
    setSelected({ topicKey: topic.entry_key, anchorId: line?.anchor_id ?? null });
    switchPanel("逐字稿");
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
  }, [lookup, pagination, session.id, current?.version_id, active, available, seek]);

  const unseen = read ? lines.filter((line) => !read.has(line.id)).length : 0;

  function resetReview() {
    browsing.current = false;
    setMissingRow(null);
    stopLookup();
    setSelected(null);
    setSearch("");
    setRead(null);
  }
  function reviewScroll({ currentTarget: panel }: React.UIEvent<HTMLDivElement>) {
    const last = autoScroll.current;
    autoScroll.current = null;
    if (last?.panel === panel && last.top === panel.scrollTop) return;
    const distance = panel.scrollHeight - panel.scrollTop - panel.clientHeight;
    if (distance > 24 || replaying) browsing.current = true;
    if (distance > 24) pause();
    // 阅读区滚到底只恢复文字跟随，不改变视频位置，也不打断搜索或引用定位。
    else if (
      distance <= 1 &&
      panel.scrollHeight > panel.clientHeight &&
      !keyword &&
      !selected &&
      !missingRow
    )
      setRead(null);
  }

  useLayoutEffect(() => {
    if (read || session.ended_at || replaying) return;
    for (const panel of [transcript.current, chronology.current]) {
      if (panel) panel.scrollTop = panel.scrollHeight;
    }
  }, [read, segments, current, panelName, session.ended_at, replaying]);

  // 回放只移动当前阅读面板。用户主动浏览后，下一次显式定位录像才恢复跟随。
  useLayoutEffect(() => {
    if (!replaying || browsing.current || keyword || selected || missingRow) return;
    const panel = panelName === "逐字稿" ? transcript.current : chronology.current;
    const row = panel?.querySelector('[aria-current="time"]');
    if (!panel?.clientHeight || !row || panel.contains(document.activeElement)) return;
    const bounds = panel.getBoundingClientRect();
    const rect = row.getBoundingClientRect();
    if (rect.top >= bounds.top && rect.bottom <= bounds.bottom) return;
    panel.scrollTop += rect.top - bounds.top - Math.max(0, (bounds.height - rect.height) / 4);
    autoScroll.current = { panel, top: panel.scrollTop };
  }, [replaying, playingLine, playingTopic, panelName, keyword, selected, missingRow]);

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

  const compact =
    !lines.length && !topics.length && !gaps.topics.length && !selected && !missingRow;
  const hasVideo = playback?.live || playback?.items.some((span) => span.kind === "VIDEO");
  return (
    <div className="@container">
      <div className="grid min-w-0 grid-cols-1 gap-x-4 gap-y-3 @[48rem]:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] @[48rem]:gap-y-0">
        <div className="min-w-0 @[48rem]:col-start-2">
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
                start={request.ms}
                onReview={pause}
                onLive={resetReview}
                onPosition={trackPosition}
                recording={session.recording_state === "RECORDING"}
              />
            </div>
          )}
        </div>
        <div
          className={cn(
            "surface-panel relative min-w-0 rounded-xl @[48rem]:col-start-1 @[48rem]:row-start-1",
            compact
              ? "h-64 @[48rem]:h-auto @[48rem]:min-h-72"
              : "h-[clamp(28rem,68dvh,46rem)] @[48rem]:h-auto @[48rem]:min-h-[26rem]",
          )}
        >
          <div className="absolute inset-0 flex flex-col overflow-hidden rounded-xl">
            <div
              role="group"
              aria-label="切换工作区"
              className="flex gap-1.5 px-4 pt-3.5 pb-2"
              onKeyDown={(event) => {
                if (event.key === "Home") switchPanel("时间轴");
                else if (event.key === "End") switchPanel("逐字稿");
                else if (event.key === "ArrowLeft" || event.key === "ArrowRight")
                  switchPanel(panelName === "逐字稿" ? "时间轴" : "逐字稿");
                else return;
                event.preventDefault();
              }}
            >
              {(["时间轴", "逐字稿"] as const).map((name) => (
                <Button
                  key={name}
                  ref={name === "逐字稿" ? transcriptTab : timelineTab}
                  variant="ghost"
                  className="h-8 rounded-lg px-2.5 font-medium aria-pressed:bg-accent/10 aria-pressed:text-accent"
                  aria-pressed={panelName === name}
                  tabIndex={panelName === name ? 0 : -1}
                  onClick={() => switchPanel(name)}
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
            <span role="status" aria-label="逐字稿更新" className="sr-only">
              {unseen > 0 && `有 ${unseen} 段新内容`}
            </span>
            <section
              className={
                panelName === "逐字稿" ? "flex min-h-0 flex-1 flex-col overflow-y-auto" : "hidden"
              }
              aria-label="逐字稿"
            >
              <div className="space-y-2 px-4 pt-1 pb-1.5 empty:hidden">
                {lines.length > 0 && (
                  <div className="flex items-center justify-between gap-2">
                    <div className="relative min-w-0 flex-1">
                      <Search
                        aria-hidden
                        className="pointer-events-none absolute left-2.5 top-2 size-4 text-muted"
                      />
                      <Input
                        ref={searchInput}
                        type="search"
                        aria-label="搜索已加载逐字稿"
                        placeholder="请输入关键词"
                        className="h-8 rounded-lg px-8 text-[13px] [&::-webkit-search-cancel-button]:hidden"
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
                      {search && (
                        <Button
                          variant="ghost"
                          size="iconCompact"
                          aria-label="清空逐字稿搜索"
                          className="absolute top-0 right-0"
                          onClick={clearSearch}
                        >
                          <X aria-hidden />
                        </Button>
                      )}
                    </div>
                    {!keyword && (
                      <CopyValue
                        compact
                        className="-mr-1"
                        label="已加载逐字稿"
                        value={() => lines.map((line) => line.text).join("\n\n")}
                      />
                    )}
                    {keyword && result && (
                      <div className="flex shrink-0 items-center">
                        <span role="status" className="mr-auto text-xs tabular-nums text-secondary">
                          <span className="sr-only">匹配 </span>
                          {resultIndex + 1} / {visible.length}
                          <span className="sr-only"> 段</span>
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
                  </div>
                )}
                {selected && (
                  <div className="space-y-1 rounded-lg bg-accent-soft px-3 py-2 text-xs leading-5 text-secondary">
                    <Button
                      variant="ghost"
                      size="iconCompact"
                      className="float-right -mt-1.5 -mr-2"
                      aria-label="关闭引用定位"
                      onClick={() => {
                        stopLookup();
                        setSelected(null);
                        transcript.current?.focus({ preventScroll: true });
                      }}
                    >
                      <X aria-hidden />
                    </Button>
                    <p role="status" className={cn("pr-6", !match && "min-h-10 max-sm:min-h-15")}>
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
                        <Button
                          size="compact"
                          onClick={() => locate(active, match ?? available[0])}
                        >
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
                <div className="flex items-center gap-2 px-4 pt-3 text-sm text-secondary">
                  <p role="status">原回看分片不在当前逐字稿中。请重新选择阅读位置。</p>
                  <Button
                    variant="ghost"
                    size="iconCompact"
                    className="ml-auto shrink-0"
                    aria-label="关闭分片提示"
                    onClick={() => (lines.length ? setMissingRow(null) : resetReview())}
                  >
                    <X aria-hidden />
                  </Button>
                </div>
              )}
              <TranscriptPanel
                panel={transcript}
                onMissing={setMissingRow}
                onScroll={reviewScroll}
                reviewFilter={read ? keyword : null}
              >
                {loading?.transcript ? (
                  <TextSkeleton label="正在加载分片" />
                ) : !visible.length && keyword ? (
                  <ReadingPlaceholder
                    icon={Search}
                    title="没有找到匹配的内容"
                    description="试试其他关键词，或查看全部已加载的逐字稿。"
                  >
                    <Button size="compact" onClick={clearSearch}>
                      清空搜索
                    </Button>
                  </ReadingPlaceholder>
                ) : !lines.length && !failures?.transcript && !pagination?.failed && !missingRow ? (
                  <ReadingPlaceholder
                    icon={AudioLines}
                    title="暂无逐字稿"
                    description={
                      hasVideo
                        ? "可以先通过播放器回看本场录像。"
                        : "转写完成后，可在这里阅读和搜索原文。"
                    }
                  >
                    {topics.length > 0 && (
                      <Button size="compact" onClick={() => switchPanel("时间轴")}>
                        查看时间轴 <ArrowRight aria-hidden />
                      </Button>
                    )}
                  </ReadingPlaceholder>
                ) : null}
                {withGaps(
                  visible,
                  keyword || loading?.transcript || !lines.length ? [] : gaps.transcript,
                  (line) => (
                    <TranscriptRow
                      key={line.id}
                      line={line}
                      ref={line === (result ?? match) ? target : null}
                      current={line === (result ?? match)}
                      playing={!!playback && !result && !match && line.id === playingLine}
                      keyword={keyword}
                      onSeek={hasVideoAt(playback, line.start_ms) ? showPlayback : undefined}
                    />
                  ),
                )}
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
              className={
                panelName === "时间轴" ? "flex min-h-0 flex-1 flex-col overflow-y-auto" : "hidden"
              }
              aria-label="主题时间轴"
            >
              {failures?.timeline && <div className="p-4">{failures.timeline}</div>}
              <div
                ref={chronology}
                onScroll={reviewScroll}
                tabIndex={0}
                className="app-scrollbar min-h-36 flex-1 overflow-y-auto px-2.5 pt-1 pb-3 empty:hidden focus-visible:-outline-offset-2"
              >
                {loading?.timeline ? (
                  <TextSkeleton label="正在读取时间轴" />
                ) : (
                  !failures?.timeline &&
                  !gaps.topics.length &&
                  !topics.length && (
                    <ReadingPlaceholder
                      icon={ListTree}
                      title={
                        current
                          ? "暂无时间轴主题"
                          : timeline === null
                            ? "时间轴尚未生成"
                            : "时间轴数据不可用"
                      }
                      description={
                        timeline === null && !session.ended_at
                          ? "直播期间每 30 秒自动检查更新。"
                          : "主题生成后，可按时间查看内容摘要。"
                      }
                    >
                      {lines.length > 0 && (
                        <Button size="compact" onClick={() => switchPanel("逐字稿")}>
                          查看逐字稿 <ArrowRight aria-hidden />
                        </Button>
                      )}
                    </ReadingPlaceholder>
                  )
                )}
                {withGaps(topics, gaps.topics, (topic) => (
                  <TimelineRow
                    key={topic.entry_key}
                    topic={topic}
                    selected={topic === active}
                    playing={!!playback && !active && topic.entry_key === playingTopic}
                    onSeek={hasVideoAt(playback, topic.start_ms) ? showPlayback : undefined}
                    onLocate={() => locate(topic, references(topic, lines).available[0])}
                  />
                ))}
              </div>
            </section>
          </div>
        </div>
        {/* 保留问答区的布局位置，未接入时不渲染空卡片。 */}
        <section aria-label="AI 问答" className="min-h-1 @[48rem]:col-start-2" />
      </div>
    </div>
  );
}
