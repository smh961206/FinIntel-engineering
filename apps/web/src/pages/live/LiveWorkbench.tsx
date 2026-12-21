import { SummaryStatus } from "./SummaryStatus";
import { SearchInput } from "../../components/ui/search-input";
import { ContentTab, ContentTabs } from "../../components/ui/content-tabs";
import { measurePlayer } from "../../lib/stickyOffset";
import { PanelHeading } from "../../components/PanelHeader";
import {
  Component,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  FileText,
  ListTree,
  Film,
  AudioLines,
  Search,
  ChevronUp,
  ChevronDown,
  ArrowRight,
  LocateFixed,
  X,
  type LucideIcon,
} from "lucide-react";

import { documentGaps, withGaps } from "./InlineGaps";
import { LiveSummary } from "./LiveSummary";
import { TimelineRow, TranscriptCopy, TranscriptParagraph } from "./ReadingItems";
import {
  anchorTime,
  playingSentence,
  groupTranscript,
  keywordPattern,
  transcriptSentences,
  type ReadingSentence,
} from "./transcriptGroups";
import { TranscriptSearchProgress, type TranscriptPagination } from "./TranscriptSearch";
import { useReading } from "./useReading";
import { SelectionActions } from "./ReadingTools";
import { Playback } from "./Playback";
import { recordingInputStalled, sessionStatus } from "./sessionPresentation";
import { offset, playbackView, type PlaybackView } from "./playbackTime";
import type { ApiSchemas } from "../../api/client";
import { expectsLiveMedia } from "../../api/live";
import { Button } from "../../components/ui/button";
import { TextSkeleton } from "../../components/Loading";
import { InlineLoading } from "../../components/ui/skeleton";
import { Input } from "../../components/ui/input";
import { cn } from "../../lib/utils";
import { readTabValue, useTabIdentity, useTabState } from "../../stores/tabState";
import { useLayoutStore } from "../../stores/layoutStore";
import { recall, remember } from "./preferences";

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
const transcriptIdleMs = 5000;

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
        <span className="relative grid size-11 place-items-center rounded-lg bg-accent-soft">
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

type PanelName = "总结" | "时间轴" | "逐字稿";

interface Props {
  summary?: ApiSchemas["LiveTranscriptSummary"] | undefined;
  session: ApiSchemas["LiveSession"];
  segments: readonly Segment[];
  timeline: ApiSchemas["Timeline"] | null | undefined;
  taskStart?: number | null;
  playback?: ApiSchemas["LivePlayback"] | undefined;
  hasMore?: boolean;
  failures?: Partial<Record<"summary" | "transcript" | "timeline" | "playback", React.ReactNode>>;
  nextPageFailed?: boolean;
  loading?: { summary?: boolean; transcript: boolean; timeline: boolean; playback: boolean };
  pagination?: TranscriptPagination;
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
function hasVideoAt(playback: PlaybackView | undefined, ms: number | null) {
  if (!playback || ms === null) return false;
  ms = playback.resolve(ms);
  if (playback.media_gaps?.some((gap) => covers(gap, ms))) return false;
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

function clampedSplit(percent: number, total: number) {
  const minLeft = 18 * 16;
  const minRight = 22 * 16;
  const splitter = 12;
  if (total < minLeft + minRight + splitter) return Math.min(75, Math.max(25, percent));
  return Math.min(
    ((total - splitter - minRight) / total) * 100,
    Math.max((minLeft / total) * 100, percent),
  );
}

interface TranscriptProps {
  panel: React.RefObject<HTMLDivElement | null>;
  onScroll: React.UIEventHandler<HTMLDivElement>;
  onAutoScroll: (panel: HTMLDivElement) => void;
  onManualScroll: () => void;
  reviewFilter: string | null;
  keepVisibleId: string | undefined;
  onMissing: (id: string) => void;
  children: React.ReactNode;
}

type ReadingPosition = { row: Element; offset: number; useText: boolean } | null;

// 只有 DOM 更新前才能测得旧稿的位置。复用同一分片节点，不按估算行高或时间定位。
class TranscriptPanel extends Component<TranscriptProps> {
  override getSnapshotBeforeUpdate(previous: TranscriptProps): ReadingPosition {
    const { reviewFilter, panel } = this.props;
    const node = panel.current;
    if (reviewFilter === null || reviewFilter !== previous.reviewFilter || !node?.clientHeight)
      return null;
    const bounds = node.getBoundingClientRect();
    const top = bounds.top;
    const preferredId = previous.keepVisibleId;
    if (preferredId) {
      const preferred = Array.from(node.getElementsByTagName("article")).find(
        (row) => row.dataset.segmentId === preferredId,
      );
      const rect = preferred?.querySelector("[data-source]")?.getBoundingClientRect();
      if (preferred && rect && rect.top < bounds.bottom && rect.bottom > top) {
        return { row: preferred, offset: rect.top - top, useText: true };
      }
    }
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
    return { row, offset: row.getBoundingClientRect().top - top, useText: false };
  }

  override componentDidUpdate(_prev: TranscriptProps, _state: unknown, position: ReadingPosition) {
    const panel = this.props.panel.current;
    if (!position || !panel?.clientHeight) return;
    const id = position.row.getAttribute("data-segment-id");
    let row: Element | undefined = panel.contains(position.row) ? position.row : undefined;
    if (!row) {
      const rows = Array.from(panel.getElementsByTagName("article"));
      row = rows.find((node) => node.dataset.segmentId === id);
      if (!row) {
        const source = position.row.getAttribute("data-source-segment-ids")?.split(" ")[0];
        const sourceOffset = Number(position.row.getAttribute("data-source-char-start") ?? 0);
        const sourceRows = rows.filter(
          (node) => source && node.dataset.sourceSegmentIds?.split(" ").includes(source),
        );
        row =
          sourceRows
            .filter(
              (node) =>
                node.dataset.sourceSegmentIds?.split(" ")[0] === source &&
                Number(node.dataset.sourceCharStart ?? 0) <= sourceOffset,
            )
            .at(-1) ?? sourceRows[0];
      }
    }
    if (!row) {
      // 搜索期间优先保持命中定位，普通阅读中原分片消失才提示。
      if (id && !this.props.reviewFilter) this.props.onMissing(id);
      return;
    }
    const measured = position.useText ? (row.querySelector("[data-source]") ?? row) : row;
    const offset = measured.getBoundingClientRect().top - panel.getBoundingClientRect().top;
    if (offset !== position.offset) {
      panel.scrollTop += offset - position.offset;
      this.props.onAutoScroll(panel);
    }
  }

  override render() {
    return (
      <div
        ref={this.props.panel}
        onScroll={this.props.onScroll}
        onWheel={this.props.onManualScroll}
        onTouchMove={this.props.onManualScroll}
        onKeyDown={(event) => {
          if (
            event.target === event.currentTarget &&
            ["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)
          )
            this.props.onManualScroll();
        }}
        tabIndex={0}
        aria-label="逐字稿分片"
        className="app-scrollbar min-h-36 flex-1 overflow-y-auto overscroll-contain px-3 pb-3 text-sm empty:hidden focus-visible:-outline-offset-2 @[48rem]:min-h-0"
      >
        {this.props.children}
      </div>
    );
  }
}

export function LiveWorkbench({
  summary,
  taskStart = null,
  playback: source,
  session,
  segments,
  timeline,
  hasMore = false,
  loading,
  failures,
  nextPageFailed,
  pagination,
}: Props) {
  const playback = useMemo(() => source && playbackView(source), [source]);
  const taskAvailable = taskStart !== null && hasVideoAt(playback, taskStart);
  const hasVideo = !!(playback?.live || playback?.items.some((span) => span.kind === "VIDEO"));
  const lines = useMemo(
    () =>
      [...new Map(segments.map((line) => [line.id, line])).values()]
        .filter((line) => line.text.trim().length > 0)
        .sort((a, b) => a.start_ms - b.start_ms || a.sequence_no - b.sequence_no),
    [segments],
  );
  const current = timeline?.content_id === session.content_id ? timeline : undefined;
  const gaps = useMemo(() => documentGaps(current, playback), [current, playback]);
  const sentences = useMemo(() => transcriptSentences(lines, gaps.transcript), [lines, gaps]);
  const paragraphs = useMemo(() => groupTranscript(sentences, gaps.transcript), [sentences, gaps]);
  const byAnchor = useMemo(() => new Map(lines.map((line) => [line.anchor_id, line])), [lines]);
  const topics = useMemo(
    () =>
      [...(current?.entries ?? [])]
        .map((topic) => {
          const line = byAnchor.get(topic.anchor_ids[0] ?? "");
          if (!line || line.start_ms !== topic.start_ms) return topic;
          const start = anchorTime(line);
          return start === topic.start_ms || (topic.end_ms !== null && start >= topic.end_ms)
            ? topic
            : { ...topic, start_ms: start };
        })
        .sort((a, b) => a.position - b.position),
    [current, byAnchor],
  );
  // 仅在跨过分片或主题边界时刷新正文，不跟随每次播放器时钟更新重绘。
  const [playingLine, setPlayingLine] = useState<string | undefined>();
  const [needsPlaybackPage, setNeedsPlaybackPage] = useState(false);
  const loadedEnd = useMemo(
    () => segments.reduce((end, line) => Math.max(end, line.end_ms), 0),
    [segments],
  );
  const lastPlaybackCursor = useRef<string | null>(null);
  const preferredPlaybackLine = useRef<string | undefined>(undefined);
  const [playingTopic, setPlayingTopic] = useState<string | undefined>();
  const [replaying, setReplaying] = useState(false);
  const playbackIntent = useRef({ play: false, muted: null as boolean | null });
  const browsing = useRef(false);
  const autoScroll = useRef(new WeakMap<HTMLDivElement, number>());
  const recordAutoScroll = useCallback((panel: HTMLDivElement) => {
    autoScroll.current.set(panel, panel.scrollTop);
  }, []);
  const scrollPanel = useCallback(
    (panel: HTMLDivElement, top: number) => {
      const before = panel.scrollTop;
      panel.scrollTop = top;
      if (panel.scrollTop !== before) recordAutoScroll(panel);
    },
    [recordAutoScroll],
  );
  const pendingReadingScroll = useRef<{ key: string; top: number } | null>(null);
  const readingScrollTimer = useRef<number | null>(null);
  const trackPosition = useCallback(
    (ms: number | null, playing: boolean, wantsPlay: boolean, muted: boolean) => {
      playbackIntent.current = { play: wantsPlay, muted };
      setReplaying(playing);
      setNeedsPlaybackPage(ms !== null && hasMore && ms >= loadedEnd);
      const preferredId = preferredPlaybackLine.current;
      const preferredSentence = preferredId
        ? sentences.find((sentence) => sentence.id === preferredId)
        : undefined;
      const source =
        (preferredSentence &&
          lines.find(
            (line) => preferredSentence.sourceIds.includes(line.id) && covers(line, ms),
          )) ??
        lines.find((line) => covers(line, ms));
      const activeSentence =
        source && ms !== null
          ? playingSentence(sentences, source, ms, preferredSentence)
          : undefined;
      if (activeSentence?.id !== preferredId) preferredPlaybackLine.current = undefined;
      setPlayingLine(activeSentence?.id);
      setPlayingTopic(topics.find((topic) => covers(topic, ms))?.entry_key);
    },
    [lines, sentences, topics, hasMore, loadedEnd],
  );
  const tab = useTabIdentity();
  const savedTranscriptScroll = readTabValue<number>(tab, "live.reading.transcriptScroll", 0);
  const savedTimelineScroll = readTabValue<number>(tab, "live.reading.timelineScroll", 0);
  const savedReadingScroll = useRef({
    transcript: savedTranscriptScroll,
    timeline: savedTimelineScroll,
  });
  const [transcriptHold, setTranscriptHold] = useState<"manual" | "inspect" | null>(() =>
    readTabValue<string>(tab, "live.reading.search", "").trim() ? "inspect" : null,
  );
  const transcriptHoldRef = useRef(transcriptHold);
  const [playbackOutside, setPlaybackOutside] = useState(false);
  const idleTimer = useRef<number | null>(null);
  const holdTranscript = useCallback((reason: "manual" | "inspect") => {
    if (idleTimer.current !== null) window.clearTimeout(idleTimer.current);
    idleTimer.current = null;
    transcriptHoldRef.current = reason;
    setTranscriptHold(reason);
    if (reason === "manual") {
      idleTimer.current = window.setTimeout(() => {
        idleTimer.current = null;
        if (transcriptHoldRef.current === "manual") {
          transcriptHoldRef.current = null;
          setTranscriptHold(null);
        }
      }, transcriptIdleMs);
    }
  }, []);
  const resumeTranscript = useCallback((respectManual = false) => {
    if (respectManual && transcriptHoldRef.current === "manual") return;
    if (idleTimer.current !== null) {
      window.clearTimeout(idleTimer.current);
      idleTimer.current = null;
    }
    transcriptHoldRef.current = null;
    setTranscriptHold(null);
  }, []);
  useEffect(
    () => () => {
      if (idleTimer.current !== null) window.clearTimeout(idleTimer.current);
    },
    [],
  );
  const [read, setRead] = useState<Set<string> | null>(() =>
    savedTranscriptScroll > 0 || savedTimelineScroll > 0 ? new Set() : null,
  );
  const [request, setRequest] = useState<{
    ms: number | null;
    revision: number;
    play: boolean;
    muted: boolean | null;
    reveal?: boolean;
  }>({
    ms: null,
    revision: 0,
    play: false,
    muted: null,
  });
  const seek = useCallback(
    (ms: number, reveal = false) => {
      if (!hasVideoAt(playback, ms)) return;
      browsing.current = false;
      const { play, muted } = playbackIntent.current;
      setRequest((old) => ({ ms, revision: old.revision + 1, reveal, play, muted }));
    },
    [playback],
  );
  const ended =
    !!session.ended_at &&
    session.platform_state === "OFFLINE" &&
    ["FINALIZING", "CLOSED"].includes(session.session_state);
  const panels: PanelName[] = ended ? ["总结", "时间轴", "逐字稿"] : ["时间轴", "逐字稿"];
  const [savedPanel, setPanelName] = useTabState<PanelName>("live.reading.panel", "逐字稿");
  const panelName: PanelName = panels.includes(savedPanel) ? savedPanel : "逐字稿";
  const summaryTab = useRef<HTMLButtonElement>(null);
  const transcriptTab = useRef<HTMLButtonElement>(null);
  const timelineTab = useRef<HTMLButtonElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const [search, setSearch] = useTabState("live.reading.search", "");
  const [composing, setComposing] = useState(false);
  const restoreSearch = useRef<{ top: number; id?: string } | null>(null);
  const [resultId, setResultId] = useState<string | null>(null);
  const [clickedLine, setClickedLine] = useState<string | null>(null);
  const [selected, setSelected] = useState<Selection | null>(null);
  const [lookup, setLookup] = useState<Lookup | null>(null);
  const [notice, setNotice] = useState("");
  const [missingRow, setMissingRow] = useState<string | null>(null);
  // 原行重新出现即结束本次提示，避免它以后在别处消失时再次误报。
  if (missingRow && sentences.some((line) => line.id === missingRow)) setMissingRow(null);
  if (clickedLine && !sentences.some((line) => line.id === clickedLine)) setClickedLine(null);
  const transcript = useRef<HTMLDivElement>(null);
  const chronology = useRef<HTMLDivElement>(null);
  const target = useRef<HTMLElement>(null);
  const keyword = search.trim();
  const results = useMemo(() => {
    if (!keyword) return [];
    const pattern = keywordPattern(keyword);
    return sentences.flatMap((line) =>
      Array.from(line.text.matchAll(pattern), (_, occurrence) => ({
        lineId: line.id,
        occurrence,
        key: `${line.id}:${occurrence}`,
      })),
    );
  }, [sentences, keyword]);
  const resultIndex = Math.max(
    0,
    results.findIndex((hit) => hit.key === resultId),
  );
  const result = results[resultIndex];
  // 迟到的修订可能在当前命中之前插入文字，继续保留当前命中。
  if (result && result.key !== resultId) setResultId(result.key);
  const searchIncomplete =
    !!keyword &&
    (hasMore || !!loading?.transcript || !!pagination?.failed || !!failures?.transcript);
  const player = useRef<HTMLDivElement>(null);
  const active = current?.entries.find((topic) => topic.entry_key === selected?.topicKey);
  const { available, total } = active ? references(active, lines) : { available: [], total: 0 };
  const index = available.findIndex((line) => line.anchor_id === selected?.anchorId);
  const match = available[index];
  const matchedSentence =
    match && sentences.find((sentence) => sentence.sourceIds.includes(match.id));
  const currentLineId = clickedLine ?? matchedSentence?.id;
  const playingLineId = playback ? playingLine : undefined;

  const pause = useCallback(
    (reason?: "seek") => {
      if (reason === "seek") browsing.current = false;
      setRead((snapshot) => snapshot ?? new Set(lines.map((line) => line.id)));
    },
    [lines],
  );

  const stopLookup = useCallback(
    (message = "") => {
      setLookup(null);
      setNotice(message);
    },
    [setLookup, setNotice],
  );

  const reviewPlayback = useCallback(
    (reason?: "seek") => {
      pause(reason);
      if (reason === "seek") {
        stopLookup();
        setSelected(null);
        setClickedLine(null);
        resumeTranscript(true);
      }
    },
    [pause, stopLookup, setSelected, resumeTranscript],
  );

  function switchPanel(name: typeof panelName) {
    stopLookup();
    setPanelName(name);
    const tab = name === "总结" ? summaryTab : name === "逐字稿" ? transcriptTab : timelineTab;
    tab.current?.focus({ preventScroll: true });
  }

  function changeSearch(value: string) {
    if (!keyword && value.trim())
      restoreSearch.current = { top: transcript.current?.scrollTop ?? 0 };
    if (!value.trim() && result && restoreSearch.current) restoreSearch.current.id = result.lineId;
    pause();
    browsing.current = true;
    holdTranscript(value.trim() ? "inspect" : "manual");
    stopLookup();
    setMissingRow(null);
    setSearch(value);
    setSelected(null);
    setResultId(null);
    setClickedLine(null);
  }

  function clearSearch() {
    changeSearch("");
    searchInput.current?.focus();
  }

  function moveResult(delta: number) {
    if (!results.length) return;
    const hit = results[(resultIndex + delta + results.length) % results.length];
    if (hit) {
      holdTranscript("inspect");
      setResultId(hit.key);
    }
  }

  const root = useRef<HTMLDivElement>(null);
  const splitLayout = useRef<HTMLDivElement>(null);
  const splitDrag = useRef<{
    pointerId: number;
    startX: number;
    startWidth: number;
    total: number;
  } | null>(null);
  const [splitPercent, setSplitPercent] = useState(() => {
    const stored = recall("split", 42);
    return stored >= 25 && stored <= 75 ? stored : 42;
  });
  const splitPercentRef = useRef(splitPercent);
  const reading = useReading();
  const [topicSearch, setTopicSearch] = useTabState("live.reading.topicSearch", "");
  const term = topicSearch.trim();
  const filtered = term
    ? topics.filter((t) =>
        [t.heading, t.summary].some((s) => s.toLowerCase().includes(term.toLowerCase())),
      )
    : topics;
  const aiHint = (
    {
      PENDING: "本场 AI 等待生成。",
      WAITING: "本场 AI 等待生成。",
      QUEUED: "本场 AI 等待生成。",
      RUNNING: "本场 AI 正在处理中。",
      PROCESSING: "本场 AI 正在处理中。",
      PARTIAL_SUCCESS: "本场 AI 仅完成了部分处理。",
      FAILED: "本场 AI 处理失败。",
    } as Record<string, string>
  )[session.ai_state];
  const showPlayback = useCallback(
    (ms: number) => {
      stopLookup();
      setSelected(null);
      setClickedLine(null);
      pause();
      resumeTranscript();
      seek(ms, true);
    },
    [pause, seek, stopLookup, setSelected, resumeTranscript],
  );

  const canSeekLine = useCallback((ms: number) => hasVideoAt(playback, ms), [playback]);
  const selectLine = useCallback(
    (line: ReadingSentence) => {
      stopLookup();
      setSelected(null);
      pause();
      const playable = canSeekLine(line.start_ms);
      setClickedLine(playable ? null : line.id);
      if (keyword && keywordPattern(keyword).test(line.text) && result?.lineId !== line.id) {
        setResultId(`${line.id}:0`);
      }
      if (playable) {
        resumeTranscript();
        preferredPlaybackLine.current = line.id;
        setPlayingLine(line.id);
        seek(line.start_ms, true);
      } else holdTranscript("inspect");
    },
    [
      stopLookup,
      pause,
      canSeekLine,
      keyword,
      seek,
      setSelected,
      result?.lineId,
      holdTranscript,
      resumeTranscript,
    ],
  );

  function locate(topic: Topic, line?: Segment) {
    holdTranscript("inspect");
    setClickedLine(null);
    restoreSearch.current = null;
    setMissingRow(null);
    pause();
    setSearch("");
    const ms = line ? anchorTime(line) : topic.start_ms;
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
      holdTranscript("inspect");
      seek(anchorTime(found));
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
  }, [
    lookup,
    pagination,
    session.id,
    current?.version_id,
    active,
    available,
    seek,
    stopLookup,
    holdTranscript,
  ]);

  const unseen = read ? lines.filter((line) => !read.has(line.id)).length : 0;

  function resetReview() {
    restoreSearch.current = null;
    browsing.current = false;
    resumeTranscript(true);
    setMissingRow(null);
    stopLookup();
    setSelected(null);
    setClickedLine(null);
    setSearch("");
    if (transcriptHold !== "manual") setRead(null);
  }
  function saveReadingScroll(key: string, top: number) {
    if (tab === null) return;
    pendingReadingScroll.current = { key, top };
    if (readingScrollTimer.current !== null) return;
    readingScrollTimer.current = window.setTimeout(() => {
      readingScrollTimer.current = null;
      const pending = pendingReadingScroll.current;
      if (pending) {
        useLayoutStore.getState().setTabValue(tab, pending.key, JSON.stringify(pending.top));
      }
    }, 160);
  }
  // 按实际播放句定位，尽量在视口上三分之一留出后续文稿的阅读空间。
  const syncTranscript = useCallback(
    (follow: boolean) => {
      const panel = transcript.current;
      const row = panel?.querySelector('[data-playing-transcript="true"]');
      if (panelName !== "逐字稿" || !panel?.clientHeight || !row) {
        setPlaybackOutside(false);
        return;
      }
      const bounds = panel.getBoundingClientRect();
      const rect = row.getBoundingClientRect();
      const within =
        rect.height > bounds.height
          ? rect.bottom > bounds.top && rect.top < bounds.bottom
          : rect.top >= bounds.top - 1 && rect.bottom <= bounds.bottom + 1;
      const readingTop = Math.max(0, Math.min(bounds.height / 3, bounds.height - rect.height - 8));
      if (
        follow &&
        transcriptHoldRef.current === null &&
        (!within || rect.top > bounds.top + readingTop + 1)
      ) {
        scrollPanel(panel, panel.scrollTop + rect.top - bounds.top - readingTop);
        setPlaybackOutside(false);
      } else setPlaybackOutside(!within);
    },
    [panelName, scrollPanel],
  );

  function returnToPlayback() {
    stopLookup();
    setSelected(null);
    setClickedLine(null);
    setMissingRow(null);
    resumeTranscript();
    syncTranscript(true);
    transcript.current?.focus({ preventScroll: true });
  }

  function holdManualReading() {
    if (hasVideo && !(keyword && transcriptHoldRef.current === "inspect")) holdTranscript("manual");
  }

  function reviewScroll({ currentTarget: panel }: React.UIEvent<HTMLDivElement>) {
    const last = autoScroll.current.get(panel);
    autoScroll.current.delete(panel);
    if (last === panel.scrollTop) return;
    const distance = panel.scrollHeight - panel.scrollTop - panel.clientHeight;
    const isTranscript = panel === transcript.current;
    if (isTranscript) {
      holdManualReading();
      syncTranscript(false);
    }
    if (distance > 24 || replaying) browsing.current = true;
    if (distance > 24) pause();
    // 无播放定位时，滚到底恢复原来的直播文字跟随。
    else if (
      distance <= 1 &&
      panel.scrollHeight > panel.clientHeight &&
      (!isTranscript || !playingLine) &&
      !keyword &&
      !selected &&
      !clickedLine &&
      !missingRow
    )
      setRead(null);
    saveReadingScroll(
      isTranscript ? "live.reading.transcriptScroll" : "live.reading.timelineScroll",
      distance > 24 ? panel.scrollTop : 0,
    );
  }

  useEffect(
    () => () => {
      if (readingScrollTimer.current !== null) window.clearTimeout(readingScrollTimer.current);
      const pending = pendingReadingScroll.current;
      if (tab !== null && pending) {
        useLayoutStore.getState().setTabValue(tab, pending.key, JSON.stringify(pending.top));
      }
    },
    [tab],
  );

  const restoredReading = useRef({ transcript: false, timeline: false });
  useLayoutEffect(() => {
    if (tab === null) return;
    const transcriptPanel = transcript.current;
    if (
      !restoredReading.current.transcript &&
      savedReadingScroll.current.transcript > 0 &&
      transcriptPanel &&
      transcriptPanel.scrollHeight > transcriptPanel.clientHeight
    ) {
      scrollPanel(transcriptPanel, savedReadingScroll.current.transcript);
      if (hasVideo && !keyword) holdTranscript("manual");
      restoredReading.current.transcript = true;
    }
    const timelinePanel = chronology.current;
    if (
      !restoredReading.current.timeline &&
      savedReadingScroll.current.timeline > 0 &&
      timelinePanel &&
      timelinePanel.scrollHeight > timelinePanel.clientHeight
    ) {
      scrollPanel(timelinePanel, savedReadingScroll.current.timeline);
      restoredReading.current.timeline = true;
    }
  }, [tab, lines.length, topics.length, panelName, scrollPanel, holdTranscript, hasVideo, keyword]);

  useLayoutEffect(() => {
    if (read || session.ended_at || replaying) return;
    const transcriptPanel = transcript.current;
    if (transcriptPanel && !playingLine && !needsPlaybackPage && !transcriptHold) {
      scrollPanel(transcriptPanel, transcriptPanel.scrollHeight);
    }
    const timelinePanel = chronology.current;
    if (timelinePanel) scrollPanel(timelinePanel, timelinePanel.scrollHeight);
  }, [
    read,
    segments,
    current,
    panelName,
    session.ended_at,
    replaying,
    playingLine,
    needsPlaybackPage,
    transcriptHold,
    scrollPanel,
  ]);

  // 暂停时拖动进度条也会报告位置。手动阅读期只刷新高亮和返回按钮。
  useLayoutEffect(() => {
    syncTranscript(transcriptHold === null && !lookup);
  }, [syncTranscript, playingLine, paragraphs, transcriptHold, lookup, loading?.transcript]);

  useEffect(() => {
    const panel = transcript.current;
    if (panelName !== "逐字稿" || !panel || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => syncTranscript(transcriptHold === null && !lookup));
    observer.observe(panel);
    return () => observer.disconnect();
  }, [syncTranscript, panelName, transcriptHold, lookup]);

  // 目标时间超过当前分页范围时复用现有游标；搜索与引用仍拥有各自的分页控制权。
  useEffect(() => {
    if (!needsPlaybackPage) {
      lastPlaybackCursor.current = null;
      return;
    }
    if (
      panelName !== "逐字稿" ||
      transcriptHold ||
      lookup ||
      !pagination?.cursor ||
      pagination.busy ||
      pagination.failed ||
      lastPlaybackCursor.current === pagination.cursor
    )
      return;
    lastPlaybackCursor.current = pagination.cursor;
    pagination.load();
  }, [needsPlaybackPage, panelName, transcriptHold, lookup, pagination]);

  // 主题阅读区沿用独立的原有回放跟随行为。
  useLayoutEffect(() => {
    if (
      panelName !== "时间轴" ||
      !replaying ||
      browsing.current ||
      keyword ||
      selected ||
      clickedLine ||
      missingRow
    )
      return;
    const panel = chronology.current;
    const row = panel?.querySelector('[aria-current="time"]');
    if (!panel?.clientHeight || !row || panel.contains(document.activeElement)) return;
    const bounds = panel.getBoundingClientRect();
    const rect = row.getBoundingClientRect();
    if (rect.top >= bounds.top && rect.bottom <= bounds.bottom) return;
    scrollPanel(
      panel,
      panel.scrollTop + rect.top - bounds.top - Math.max(0, (bounds.height - rect.height) / 4),
    );
  }, [replaying, playingTopic, panelName, keyword, selected, clickedLine, missingRow, scrollPanel]);

  useLayoutEffect(() => {
    const panel = transcript.current;
    const row = target.current;
    if (selected && row && panel) {
      if (panel.clientHeight) {
        const bounds = panel.getBoundingClientRect();
        const rect = row.getBoundingClientRect();
        scrollPanel(
          panel,
          panel.scrollTop + rect.top - bounds.top - Math.max(8, (bounds.height - rect.height) / 4),
        );
      }
      row.scrollIntoView({ block: "nearest" });
      recordAutoScroll(panel);
      syncTranscript(false);
    }
    // 仅响应显式定位，分页补载和时间轴修订不移动阅读位置。
  }, [selected, recordAutoScroll, scrollPanel, syncTranscript]);

  useLayoutEffect(() => {
    if (request.reveal) player.current?.scrollIntoView({ block: "nearest" });
  }, [request]);
  useLayoutEffect(() => {
    const panel = transcript.current;
    if (!panel) return;
    if (keyword) {
      if (transcriptHoldRef.current !== "inspect") return;
      const row = panel.querySelector('[data-active-search-hit="true"]')?.getBoundingClientRect();
      const bounds = panel.getBoundingClientRect();
      if (!row || !panel.clientHeight) return;
      if (row.top < bounds.top || row.height > bounds.height)
        scrollPanel(panel, panel.scrollTop + row.top - bounds.top - 8);
      else if (row.bottom > bounds.bottom)
        scrollPanel(panel, panel.scrollTop + row.bottom - bounds.bottom + 8);
    } else if (restoreSearch.current) {
      const { id, top } = restoreSearch.current;
      restoreSearch.current = null;
      const row =
        id &&
        Array.from(panel.getElementsByTagName("article")).find(
          (node) => node.dataset.segmentId === id,
        );
      if (row)
        scrollPanel(
          panel,
          panel.scrollTop + row.getBoundingClientRect().top - panel.getBoundingClientRect().top - 8,
        );
      else scrollPanel(panel, top);
    }
    syncTranscript(false);
  }, [keyword, resultId, panelName, transcriptHold, scrollPanel, syncTranscript]);

  const compact =
    !lines.length && !topics.length && !gaps.topics.length && !selected && !missingRow;

  const applySplit = useCallback((percent: number, total: number) => {
    const next = clampedSplit(percent, total);
    splitPercentRef.current = next;
    setSplitPercent(next);
  }, []);

  function resetSplit() {
    const total = splitLayout.current?.clientWidth ?? 0;
    if (total > 0) applySplit(42, total);
    else {
      splitPercentRef.current = 42;
      setSplitPercent(42);
    }
    remember("split", splitPercentRef.current);
  }

  useEffect(() => {
    const node = splitLayout.current;
    if (!node) return;
    const adjust = () => {
      if (node.clientWidth > 0) applySplit(splitPercentRef.current, node.clientWidth);
    };
    adjust();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(adjust);
      observer.observe(node);
      return () => observer.disconnect();
    }
    window.addEventListener("resize", adjust);
    return () => window.removeEventListener("resize", adjust);
  }, [applySplit]);

  function startSplit(event: React.PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    const total = splitLayout.current?.clientWidth ?? 0;
    const left = root.current?.getBoundingClientRect().width ?? 0;
    if (total <= 0 || left <= 0) return;
    splitDrag.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startWidth: left,
      total,
    };
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      /* 旧浏览器或测试 DOM 不支持指针捕获时仍可拖动。 */
    }
    event.preventDefault();
  }

  function moveSplit(event: React.PointerEvent<HTMLDivElement>) {
    const drag = splitDrag.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const width = drag.startWidth + event.clientX - drag.startX;
    applySplit((width / drag.total) * 100, drag.total);
  }

  function finishSplit(event: React.PointerEvent<HTMLDivElement>) {
    const drag = splitDrag.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    splitDrag.current = null;
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {
      /* 指针已由浏览器释放。 */
    }
    remember("split", splitPercentRef.current);
  }

  function keyboardSplit(event: React.KeyboardEvent<HTMLDivElement>) {
    const total = splitLayout.current?.clientWidth ?? 0;
    if (event.key === "Home") {
      event.preventDefault();
      resetSplit();
      return;
    }
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    if (total <= 0) return;
    event.preventDefault();
    const step = event.shiftKey ? 4 : 2;
    applySplit(splitPercentRef.current + (event.key === "ArrowRight" ? step : -step), total);
    remember("split", splitPercentRef.current);
  }

  return (
    <div className="@container min-h-0 flex-1">
      <div
        ref={splitLayout}
        style={{ "--split-left": `${splitPercent}%` } as React.CSSProperties}
        className="grid min-w-0 grid-cols-1 gap-x-4 gap-y-3 @[48rem]:h-full @[48rem]:min-h-[26rem] @[48rem]:grid-cols-[minmax(18rem,var(--split-left))_0.75rem_minmax(22rem,1fr)] @[48rem]:grid-rows-[auto_minmax(0,1fr)] @[48rem]:gap-x-0 @[48rem]:gap-y-0"
      >
        <div
          ref={hasVideo ? measurePlayer : undefined}
          className={cn("min-w-0 @[48rem]:col-start-3", hasVideo && "live-player self-start z-10")}
        >
          {loading?.playback && (
            <div className="surface-panel flex items-center px-4 py-3">
              <InlineLoading label="正在读取录像索引" />
            </div>
          )}
          {!playback && failures?.playback && (
            <section aria-label="录像索引" className="surface-panel p-4">
              <PanelHeading icon={Film} className="mb-3">
                媒体回放
              </PanelHeading>
              {failures.playback}
            </section>
          )}
          {playback && (
            <div ref={player} className="scroll-my-3">
              {taskStart !== null && !taskAvailable && request.revision === 0 && (
                <p role="status" className="mb-2 rounded-md bg-warning/10 p-2 text-xs text-warning">
                  任务分片起点 {offset(taskStart, true)} 暂无可用录像，未定位。
                </p>
              )}
              <Playback
                topics={topics}
                indexFailure={failures?.playback}
                key={request.revision}
                playback={playback}
                start={request.ms ?? (taskAvailable ? taskStart : null)}
                startPlaying={request.play}
                startMuted={request.muted}
                onReview={reviewPlayback}
                onLive={resetReview}
                onPosition={trackPosition}
                archivePending={
                  session.recording_state === "STOPPED" &&
                  session.recording_validation_state === "PENDING"
                }
                recording={expectsLiveMedia(session)}
                liveConfirmed={
                  sessionStatus(session).state === "LIVE" && !recordingInputStalled(session)
                }
                retrying={
                  session.recorded_ms > 0 &&
                  ["RETRY_WAIT", "RECONNECT_WAIT"].includes(session.recording_state)
                }
              />
            </div>
          )}
        </div>
        <div
          ref={root}
          data-reading-panel
          style={
            {
              "--read-size": String(reading.size) + "px",
              "--read-line": String(reading.line),
            } as React.CSSProperties
          }
          className={cn(
            "surface-panel relative min-w-0 rounded-lg @[48rem]:col-start-1 @[48rem]:row-span-2 @[48rem]:row-start-1 @[48rem]:h-auto @[48rem]:min-h-0",
            compact ? "h-64" : "h-[clamp(28rem,68dvh,46rem)]",
            hasVideo &&
              "@max-[48rem]:h-[max(15rem,calc(100dvh_-_11rem_-_var(--detail-height,0px)_-_clamp(13rem,56.25cqw,68vh)))]",
          )}
        >
          <div className="absolute inset-0 mx-auto flex max-w-4xl flex-col overflow-clip rounded-lg">
            <ContentTabs
              aria-label="切换工作区"
              className="reading-tabs bg-surface px-2 pt-3.5 pb-2"
              onKeyDown={(event) => {
                if (event.key === "Home") switchPanel(ended ? "总结" : "时间轴");
                else if (event.key === "End") switchPanel("逐字稿");
                else if (event.key === "ArrowLeft" || event.key === "ArrowRight")
                  switchPanel(
                    panels[
                      (panels.indexOf(panelName) +
                        (event.key === "ArrowRight" ? 1 : -1) +
                        panels.length) %
                        panels.length
                    ] ?? "逐字稿",
                  );
                else return;
                event.preventDefault();
              }}
            >
              {panels.map((name) => (
                <ContentTab
                  key={name}
                  ref={
                    name === "总结" ? summaryTab : name === "逐字稿" ? transcriptTab : timelineTab
                  }
                  active={panelName === name}
                  tabIndex={panelName === name ? 0 : -1}
                  onClick={() => switchPanel(name)}
                >
                  {name === "总结" ? (
                    <FileText aria-hidden />
                  ) : name === "时间轴" ? (
                    <ListTree aria-hidden />
                  ) : (
                    <AudioLines aria-hidden />
                  )}
                  {name}
                  {((name === "总结" && failures?.summary) ||
                    (name === "逐字稿" && failures?.transcript) ||
                    (name === "时间轴" && failures?.timeline)) && (
                    <span className="size-1.5 rounded-full bg-warning">
                      <span className="sr-only">加载异常</span>
                    </span>
                  )}
                </ContentTab>
              ))}
            </ContentTabs>
            {ended && (
              <section
                aria-label="整场总结"
                className={
                  panelName === "总结"
                    ? "app-scrollbar min-h-0 flex-1 overflow-y-auto overscroll-contain"
                    : "hidden"
                }
              >
                {failures?.summary && <div className="p-4">{failures.summary}</div>}
                {loading?.summary ? (
                  <p role="status" className="p-5 text-sm text-muted">
                    正在读取整场总结…
                  </p>
                ) : !summary &&
                  !failures?.summary &&
                  session.analysis_progress &&
                  session.analysis_progress.summary_state !== "NONE" ? (
                  <SummaryStatus
                    progress={session.analysis_progress}
                    open={() => switchPanel("逐字稿")}
                  />
                ) : !summary ? (
                  failures?.summary ? null : (
                    <ReadingPlaceholder
                      icon={FileText}
                      title="暂无整场总结"
                      description={aiHint ?? "总结发布后，可在这里查看本场要点和引用原文。"}
                    >
                      {topics.length > 0 ? (
                        <Button size="compact" onClick={() => switchPanel("时间轴")}>
                          查看时间轴 <ArrowRight aria-hidden />
                        </Button>
                      ) : lines.length > 0 ? (
                        <Button size="compact" onClick={() => switchPanel("逐字稿")}>
                          查看逐字稿 <ArrowRight aria-hidden />
                        </Button>
                      ) : null}
                    </ReadingPlaceholder>
                  )
                ) : summary.session_id !== session.id ||
                  summary.content_id !== session.content_id ? (
                  <p role="alert" className="p-5 text-sm text-warning">
                    总结与当前场次不匹配。
                  </p>
                ) : (
                  <LiveSummary
                    key={summary.version}
                    summary={summary}
                    sources={byAnchor}
                    canSeek={canSeekLine}
                    onSeek={showPlayback}
                  />
                )}
              </section>
            )}
            <SelectionActions root={root} id={session.id} />
            <span role="status" aria-label="逐字稿更新" className="sr-only">
              {unseen > 0 && `有 ${unseen} 段新内容`}
            </span>
            <section
              className={
                panelName === "逐字稿"
                  ? "flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-contain"
                  : "hidden"
              }
              aria-label="逐字稿"
            >
              <div className="space-y-2 px-4 pt-1 pb-1.5 empty:hidden">
                {(lines.length > 0 || hasMore || !!search) && (
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 flex-1 items-center rounded-lg border border-border bg-surface focus-within:border-accent/60">
                      <Search aria-hidden className="ml-2.5 size-4 shrink-0 text-muted" />
                      <Input
                        ref={searchInput}
                        type="search"
                        aria-label="搜索整场逐字稿"
                        placeholder="请输入关键词"
                        className="h-8 min-w-0 flex-1 rounded-none border-0 bg-transparent px-2 text-[13px] focus:ring-0 [&::-webkit-search-cancel-button]:hidden"
                        value={search}
                        onCompositionStart={() => setComposing(true)}
                        onCompositionEnd={() => setComposing(false)}
                        onBlur={() => setComposing(false)}
                        onChange={(event) => changeSearch(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.nativeEvent.isComposing || !keyword) return;
                          if (event.key === "Escape") {
                            event.preventDefault();
                            clearSearch();
                          }
                          if (event.key === "Enter") {
                            event.preventDefault();
                            moveResult(event.shiftKey ? -1 : 1);
                          }
                        }}
                      />
                      {keyword && (
                        <div className="flex shrink-0 items-center gap-0.5 pr-0.5">
                          <span
                            role="status"
                            className="whitespace-nowrap px-1 text-xs tabular-nums text-muted"
                          >
                            <span className="sr-only">匹配 </span>
                            {result ? resultIndex + 1 : 0} / {results.length}
                            <span className="sr-only"> 处</span>
                          </span>
                          <Button
                            size="iconCompact"
                            variant="ghost"
                            aria-label="上一处匹配"
                            title="上一处匹配（Shift + Enter）"
                            disabled={results.length < 2}
                            onClick={() => moveResult(-1)}
                          >
                            <ChevronUp aria-hidden />
                          </Button>
                          <Button
                            size="iconCompact"
                            variant="ghost"
                            aria-label="下一处匹配"
                            title="下一处匹配（Enter）"
                            disabled={results.length < 2}
                            onClick={() => moveResult(1)}
                          >
                            <ChevronDown aria-hidden />
                          </Button>
                        </div>
                      )}
                    </div>
                    {search ? (
                      <Button
                        variant="secondary"
                        size="compact"
                        aria-label="清空逐字稿搜索"
                        onClick={clearSearch}
                      >
                        取消
                      </Button>
                    ) : (
                      lines.length > 0 && (
                        <TranscriptCopy
                          className="-mr-1"
                          label={hasMore || pagination?.failed ? "已加载逐字稿" : "整场逐字稿"}
                          lines={sentences.some((s) => s.timing) ? sentences : lines}
                          origin={playback?.origin_ms ?? 0}
                        />
                      )
                    )}
                  </div>
                )}
                {keyword && !result && !searchIncomplete && (
                  <p role="status" className="px-1 text-xs text-muted">
                    没有找到匹配的内容
                  </p>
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
                        resumeTranscript(true);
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
                          holdTranscript("inspect");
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
              {keyword && !composing && hasMore && pagination && (
                <TranscriptSearchProgress
                  key={keyword}
                  pagination={pagination}
                  active={panelName === "逐字稿"}
                  hasContent={!!lines.length}
                />
              )}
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
              <div className="relative flex min-h-0 flex-1 flex-col">
                <TranscriptPanel
                  panel={transcript}
                  onAutoScroll={recordAutoScroll}
                  onManualScroll={holdManualReading}
                  onMissing={setMissingRow}
                  onScroll={reviewScroll}
                  reviewFilter={read ? keyword : null}
                  keepVisibleId={
                    transcriptHold === "inspect" ? (result?.lineId ?? currentLineId) : undefined
                  }
                >
                  {loading?.transcript ? (
                    <TextSkeleton label="正在加载分片" />
                  ) : !keyword &&
                    !hasMore &&
                    !lines.length &&
                    !failures?.transcript &&
                    !pagination?.failed &&
                    !missingRow ? (
                    <ReadingPlaceholder
                      icon={AudioLines}
                      title="暂无逐字稿"
                      description={
                        aiHint ??
                        (hasVideo
                          ? "可以先通过播放器回看本场录像。"
                          : "转写完成后，可在这里阅读和搜索原文。")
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
                    paragraphs,
                    loading?.transcript || !lines.length ? [] : gaps.transcript,
                    (paragraph) => (
                      <TranscriptParagraph
                        key={paragraph.lines[0]?.id}
                        lines={paragraph.lines}
                        origin={playback?.origin_ms ?? 0}
                        target={target}
                        currentId={
                          paragraph.lines.some((line) => line.id === currentLineId)
                            ? currentLineId
                            : undefined
                        }
                        playingId={
                          paragraph.lines.some((line) => line.id === playingLineId)
                            ? playingLineId
                            : undefined
                        }
                        keyword={keyword}
                        activeHit={
                          paragraph.lines.some((line) => line.id === result?.lineId)
                            ? result
                            : undefined
                        }
                        onSelect={selectLine}
                        canSeek={canSeekLine}
                      />
                    ),
                    playback?.origin_ms,
                  )}
                </TranscriptPanel>
                {panelName === "逐字稿" &&
                  (playbackOutside || (needsPlaybackPage && transcriptHold !== null)) && (
                    <Button
                      size="compact"
                      className="absolute right-4 bottom-3 z-10 gap-1.5 rounded-full border-accent/20 bg-surface text-accent shadow-md hover:bg-accent-soft"
                      onClick={returnToPlayback}
                    >
                      <LocateFixed aria-hidden /> 回到当前播放位置
                    </Button>
                  )}
              </div>
              {nextPageFailed && failures?.transcript && (
                <div className="border-t border-border p-3">{failures.transcript}</div>
              )}
              {!keyword && hasMore && pagination && !pagination.failed && (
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
                panelName === "时间轴"
                  ? "flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-contain"
                  : "hidden"
              }
              aria-label="主题时间轴"
            >
              {panelName === "时间轴" && topics.length > 0 && (
                <div className="relative mx-4 my-1.5">
                  <SearchInput
                    type="search"
                    label="搜索时间轴"
                    placeholder="搜索主题或摘要"
                    value={topicSearch}
                    onChange={(value) => {
                      setTopicSearch(value);
                      if (chronology.current) chronology.current.scrollTop = 0;
                    }}
                  />
                </div>
              )}
              {failures?.timeline && <div className="p-4">{failures.timeline}</div>}
              <div
                ref={chronology}
                onScroll={reviewScroll}
                tabIndex={0}
                className="app-scrollbar min-h-36 flex-1 overflow-y-auto overscroll-contain px-2.5 pt-1 pb-3 empty:hidden focus-visible:-outline-offset-2 @[48rem]:min-h-0"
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
                        aiHint ??
                        (timeline === null && !session.ended_at
                          ? "直播期间每 30 秒自动检查更新。"
                          : "主题生成后，可按时间查看内容摘要。")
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
                {term && !!topics.length && !filtered.length && (
                  <ReadingPlaceholder icon={Search} title="未找到匹配的主题">
                    <Button size="compact" onClick={() => setTopicSearch("")}>
                      清空搜索
                    </Button>
                  </ReadingPlaceholder>
                )}
                {withGaps(
                  filtered,
                  term ? [] : gaps.topics,
                  (topic) => (
                    <TimelineRow
                      keyword={term}
                      key={topic.entry_key}
                      topic={topic}
                      selected={topic.entry_key === active?.entry_key}
                      playing={!!playback && !active && topic.entry_key === playingTopic}
                      onSeek={hasVideoAt(playback, topic.start_ms) ? showPlayback : undefined}
                      onLocate={() => locate(topic, references(topic, lines).available[0])}
                    />
                  ),
                  playback?.origin_ms,
                )}
              </div>
            </section>
          </div>
        </div>
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="调整逐字稿与播放器宽度"
          aria-valuemin={25}
          aria-valuemax={75}
          aria-valuenow={Math.round(splitPercent)}
          tabIndex={0}
          title="拖动调整宽度；方向键微调；Home 或双击恢复默认"
          onPointerDown={startSplit}
          onPointerMove={moveSplit}
          onPointerUp={finishSplit}
          onPointerCancel={finishSplit}
          onDoubleClick={resetSplit}
          onKeyDown={keyboardSplit}
          className="group relative hidden min-h-0 cursor-col-resize touch-none items-stretch justify-center select-none @[48rem]:col-start-2 @[48rem]:row-span-2 @[48rem]:row-start-1 @[48rem]:flex"
        >
          <span
            aria-hidden
            data-testid="split-divider-handle"
            className="absolute top-1/2 left-0 z-10 flex h-8 w-4 shrink-0 -translate-x-1/2 -translate-y-1/2 touch-none cursor-col-resize items-center justify-center gap-0.5 rounded-full border border-border bg-surface shadow-sm transition-colors group-hover:border-accent/60 group-focus-visible:border-accent"
          >
            <span
              data-testid="split-divider-bar"
              className="pointer-events-none h-3 w-0.5 rounded-full bg-secondary/80"
            />
            <span
              data-testid="split-divider-bar"
              className="pointer-events-none h-3 w-0.5 rounded-full bg-secondary/80"
            />
          </span>
        </div>
        {/* 保留问答区的布局位置，未接入时不渲染空卡片。 */}
        <section aria-label="AI 问答" className="min-h-1 @[48rem]:col-start-3" />
      </div>
    </div>
  );
}
