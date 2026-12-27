import { taskVersionMessage, type TaskResultOrigin } from "./useTaskResultOrigin";
import { TaskResultNotice } from "./TaskResultNotice";
import { readingTopic } from "./digestText";
import { SummaryStatus } from "./SummaryStatus";
import { ContentTab, ContentTabs } from "../../components/ui/content-tabs";
import { measurePlayer } from "../../lib/stickyOffset";
import { PanelHeading } from "../../components/PanelHeader";
import {
  Fragment,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { FileText, ListTree, Film, AudioLines, ArrowRight, LocateFixed, X } from "lucide-react";

import { documentGaps, readingListGaps, withGaps } from "./InlineGaps";
import { LiveSummary } from "./LiveSummary";
import { ReadingPlaceholder } from "./ReadingPlaceholder";
import { liveTitle } from "./sessionTitle";
import { TimelineRow, TranscriptCopy, TranscriptParagraph } from "./ReadingItems";
import { playingSentence, keywordPattern, type ReadingSentence } from "./transcriptGroups";
import { TranscriptSearchProgress, type TranscriptPagination } from "./TranscriptSearch";
import { useReading } from "./useReading";
import { SelectionActions } from "./ReadingTools";
import { advanceSubtitle, buildSubtitleTracks, type SubtitleCue } from "./subtitleTracks";
import { Playback } from "./Playback";
import {
  canReadSummary,
  defaultReadingPanel,
  readingPanels,
  type PanelName,
  recordingInputStalled,
  sessionStatus,
} from "./sessionPresentation";
import { covers, hasVideoAt, offset, playbackView, readingTarget } from "./playbackTime";
import type { ApiSchemas } from "../../api/client";
import { expectsLiveMedia } from "../../api/live";
import { Button } from "../../components/ui/button";
import { TextSkeleton } from "../../components/Loading";
import { InlineLoading } from "../../components/ui/skeleton";
import { ReadingSearch, SearchableReading } from "./ReadingNavigation";
import { CopyValue, ManualCopy } from "../../components/CopyValue";
import { cn } from "../../lib/utils";
import { readTabValue, useTabIdentity, useTabState } from "../../stores/tabState";
import { useLayoutStore } from "../../stores/layoutStore";
import { SegmentedControl } from "../../components/ui/segmented-control";
import { Switch } from "../../components/ui/switch-track";
import {
  editionSearchHit,
  editionSentence,
  editions,
  type Edition,
  type ReadingChoice,
} from "./readingEdition";
import { useTranscriptEdition } from "./useTranscriptEdition";
import { TranscriptChanges } from "./TranscriptChanges";
import { TranscriptPanel } from "./TranscriptPanel";
import { transcriptAnchor, transcriptAnchorKey, useTranscriptResume } from "./useTranscriptResume";
import { useWorkbenchSplit } from "./useWorkbenchSplit";

type Segment = ApiSchemas["TranscriptSegment"];
function ResumeReading({ onClick, latest = false }: { onClick: () => void; latest?: boolean }) {
  return (
    <Button
      size="compact"
      className="absolute right-4 bottom-3 z-10 gap-1.5 pointer-coarse:min-h-11 rounded-full border-accent/20 bg-surface text-accent shadow-md hover:bg-accent-soft"
      onClick={onClick}
    >
      <LocateFixed aria-hidden /> {latest ? "回到最新内容" : "回到当前播放位置"}
    </Button>
  );
}

type Topic = ApiSchemas["TimelineEntry"];

function followLabel(held: boolean, playing: boolean, latest: boolean) {
  if (held) return "自由阅读";
  if (playing) return "跟随播放";
  return latest ? "跟随最新" : "自由阅读";
}

const maxSliceLookupPages = 10;

interface Props {
  origin?: TaskResultOrigin | null;
  summary?: ApiSchemas["LiveTranscriptSummary"] | undefined;
  session: ApiSchemas["LiveSession"];
  segments: readonly Segment[];
  timeline: ApiSchemas["Timeline"] | null | undefined;
  taskStart?: number | null;
  taskSequence?: number | null;
  openPanel?: PanelName;
  playback?: ApiSchemas["LivePlayback"] | undefined;
  hasMore?: boolean;
  failures?: Partial<Record<"summary" | "transcript" | "timeline" | "playback", React.ReactNode>>;
  nextPageFailed?: boolean;
  loading?: { summary?: boolean; transcript: boolean; timeline: boolean; playback: boolean };
  pagination?: TranscriptPagination;
}

export function LiveWorkbench({
  origin,
  summary,
  taskStart = null,
  taskSequence = null,
  openPanel,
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
  const hasVideo = !!(playback?.live || playback?.items.some((span) => span.kind === "VIDEO"));
  const lines = useMemo(
    () =>
      [...new Map(segments.map((line) => [line.id, line])).values()]
        .filter((line) => line.text.trim().length > 0)
        .sort((a, b) => a.start_ms - b.start_ms || a.sequence_no - b.sequence_no),
    [segments],
  );
  const transcriptUnavailable =
    session.analysis_progress?.summary_state === "UNAVAILABLE" && lines.length === 0;
  const current = timeline?.content_id === session.content_id ? timeline : undefined;
  const reportedEmpty = session.analysis_progress?.empty_asr_ranges;
  const [showEmptyFor, setShowEmptyFor] = useState<string | null>(null);
  const showEmpty = showEmptyFor === session.id;
  // 旧场次可能没有空白分片行。只有全稿读取完成后才可使用末行以后的已核验时段。
  const limitToLoaded =
    hasMore ||
    loading?.transcript ||
    !!failures?.transcript ||
    pagination?.failed ||
    nextPageFailed;
  const loadedEnd = useMemo(
    () =>
      limitToLoaded ? segments.reduce((end, line) => Math.max(end, line.end_ms), 0) : Infinity,
    [segments, limitToLoaded],
  );
  const gaps = useMemo(
    () => documentGaps(current, playback, reportedEmpty, lines, loadedEnd),
    [current, playback, reportedEmpty, lines, loadedEnd],
  );
  // 仅过滤阅读提示。排版和字幕仍使用完整边界。
  const listGaps = useMemo(
    () => ({
      hasEmpty: gaps.transcript.some((gap) => gap.emptyAsr),
      transcript: readingListGaps(gaps.transcript, showEmpty),
      topics: readingListGaps(gaps.topics),
    }),
    [gaps, showEmpty],
  );
  const {
    edition,
    setEdition,
    raw,
    sources,
    rows,
    sentences,
    paragraphs,
    comparisons,
    hasCorrections,
    mixed,
    missingRaw,
    copyLines,
  } = useTranscriptEdition(lines, gaps.transcript);
  const topics = useMemo(
    () => (current?.entries ?? []).map(readingTopic).sort((a, b) => a.position - b.position),
    [current],
  );
  const topicPlayback = useMemo(() => {
    const targets = new Map<string, number>();
    const markers: Topic[] = [];
    for (const topic of topics) {
      const target = readingTarget(playback, topic);
      if (target === null) continue;
      targets.set(topic.entry_key, target);
      markers.push({ ...topic, start_ms: target });
    }
    return { targets, markers };
  }, [playback, topics]);
  // 任务给的是原分片起点，重排后的句子可能跨片或使用估计时间。
  // 不同 part 可重用序号。只有序号时需要读完才能排除重复。
  const taskSource = useMemo(() => {
    if (openPanel === "时间轴" || openPanel === "总结") return;
    if (taskStart === null && (taskSequence === null || hasMore)) return;
    const matches = lines.filter(
      (line) =>
        (taskStart === null || line.start_ms === taskStart) &&
        (taskSequence === null || line.sequence_no === taskSequence),
    );
    return matches.length === 1 ? matches[0] : undefined;
  }, [hasMore, lines, openPanel, taskSequence, taskStart]);
  const taskEnd =
    openPanel === "时间轴"
      ? topics.find((item) => item.start_ms === taskStart)?.end_ms
      : taskSource?.end_ms;
  // 没有转写结果时，任务仍可能持有可信的原音频时间。
  const taskPosition = readingTarget(playback, { start_ms: taskStart, end_ms: taskEnd ?? null });
  // 首次回放定位落在音画边界时，需要等目标行给出终点，防止先挂载在错误位置。
  const awaitingTarget =
    origin?.pending ||
    (taskStart !== null &&
      playback?.media_gaps?.some((item) => covers(item, taskStart)) &&
      (openPanel === "时间轴" ? loading?.timeline : loading?.transcript));
  // 仅在跨过分片或主题边界时刷新正文，不跟随每次播放器时钟更新重绘。
  const [playingLine, setPlayingLine] = useState<string | undefined>();
  const subtitleAt = useMemo(() => buildSubtitleTracks(lines, gaps.transcript), [lines, gaps]);
  const [subtitle, setSubtitle] = useState<SubtitleCue>();
  const [needsPlaybackPage, setNeedsPlaybackPage] = useState(false);
  const lastPlaybackCursor = useRef<string | null>(null);
  const preferredPlaybackLine = useRef<ReadingChoice | undefined>(undefined);
  const [playingTopic, setPlayingTopic] = useState<string | undefined>();
  const [replaying, setReplaying] = useState(false);
  const playbackIntent = useRef({ play: false, muted: null as boolean | null });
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
  const pendingReadingScroll = useRef(new Map<string, string>());
  const readingScrollTimer = useRef<number | null>(null);
  const trackPosition = useCallback(
    (ms: number | null, playing: boolean, wantsPlay: boolean, muted: boolean) => {
      playbackIntent.current = { play: wantsPlay, muted };
      setReplaying(playing);
      setNeedsPlaybackPage(ms !== null && hasMore && ms >= loadedEnd);
      const preferred = preferredPlaybackLine.current;
      const preferredSentence = preferred
        ? editionSentence(preferred, raw, sentences, sources)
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
      const selected = preferred?.line.sourceIds.includes(source?.id ?? "") ? preferred : undefined;
      if (!selected || (preferredSentence && activeSentence?.id !== preferredSentence.id))
        preferredPlaybackLine.current = undefined;
      const cue =
        source && ms !== null
          ? subtitleAt(source.id, ms, selected?.line, selected?.raw)
          : undefined;
      setSubtitle((previous) => advanceSubtitle(previous, cue, wantsPlay));
      setPlayingLine(activeSentence?.id);
      setPlayingTopic(topics.find((topic) => covers(topic, ms))?.entry_key);
    },
    [lines, sources, raw, sentences, subtitleAt, topics, hasMore, loadedEnd],
  );
  const tab = useTabIdentity();
  const savedTranscriptScroll = readTabValue<number>(tab, "live.reading.transcriptScroll", 0);
  const savedTimelineScroll = readTabValue<number>(tab, "live.reading.timelineScroll", 0);
  const initialTimelineScroll = useRef(savedTimelineScroll);
  const [transcriptHold, setTranscriptHold] = useState<"manual" | "inspect" | null>(() =>
    readTabValue<string>(tab, "live.reading.search", "").trim() ? "inspect" : null,
  );
  const transcriptHoldRef = useRef(transcriptHold);
  const [playbackOutside, setPlaybackOutside] = useState(false);
  const [timelineHold, setTimelineHold] = useState(
    () =>
      savedTimelineScroll > 0 ||
      !!readTabValue<string>(tab, "live.reading.timelineSearch", "").trim(),
  );
  // 只由阅读者恢复跟随。持续更新播放高亮，不以静止时间推断已读完。
  const holdTranscript = useCallback((reason: "manual" | "inspect") => {
    transcriptHoldRef.current = reason;
    setTranscriptHold(reason);
  }, []);
  const [read, setRead] = useState<Set<string> | null>(() =>
    savedTranscriptScroll > 0 ? new Set() : null,
  );
  function resumeTranscript() {
    transcriptHoldRef.current = null;
    setTranscriptHold(null);
    setRead(null);
  }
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
      const { play, muted } = playbackIntent.current;
      setRequest((old) => ({ ms, revision: old.revision + 1, reveal, play, muted }));
    },
    [playback],
  );
  const ended = canReadSummary(session);
  const panels = readingPanels(ended);
  const [savedPanel, setPanelName] = useTabState<PanelName>(
    "live.reading.panel",
    defaultReadingPanel,
  );
  const panelName: PanelName = panels.includes(savedPanel) ? savedPanel : defaultReadingPanel;
  const openedPanel = useRef(false);
  useEffect(() => {
    if (openedPanel.current || !openPanel) return;
    if (openPanel === "总结" && !ended) return;
    openedPanel.current = true;
    setPanelName(openPanel);
  }, [ended, openPanel, setPanelName]);
  const summaryTab = useRef<HTMLButtonElement>(null);
  const transcriptTab = useRef<HTMLButtonElement>(null);
  const timelineTab = useRef<HTMLButtonElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const [search, setSearch] = useTabState("live.reading.search", "");
  const [composing, setComposing] = useState(false);
  const restoreSearch = useRef<{ top: number; id?: string } | null>(null);
  const [resultId, setResultId] = useState<
    string | (ReadingChoice & { occurrence: number }) | null
  >(null);
  const [clicked, setClickedLine] = useState<
    | (ReadingChoice & {
        lookup?: {
          topic: boolean;
          source: Pick<Segment, "id" | "anchor_id" | "raw_version_id" | "corrected_version_id">;
        };
      })
    | null
  >(null);
  const [missingRow, setMissingRow] = useState<string | null>(null);
  // 原行重新出现即结束本次提示，避免它以后在别处消失时再次误报。
  if (missingRow && sentences.some((line) => line.id === missingRow)) setMissingRow(null);
  const transcript = useRef<HTMLDivElement>(null);
  const summaryPanel = useRef<HTMLDivElement>(null);
  const [manualTimeline, setManualTimeline] = useState<string | null>(null);
  const chronology = useRef<HTMLDivElement>(null);
  const [topicOrigin, setTopicOrigin] = useState<{
    sessionId: string;
    version: string;
    entry: string;
    anchor: string;
  }>();
  // 主题的第一个锚点才是原句出处。时间相同、次要引用命中均不能替代它。
  const linked = useMemo(() => {
    if (!topicOrigin) return;
    const valid =
      topicOrigin.sessionId === session.id &&
      current?.version_id === topicOrigin.version &&
      current.entries.some(
        (item) => item.entry_key === topicOrigin.entry && item.anchor_ids[0] === topicOrigin.anchor,
      );
    const matches = valid ? lines.filter((item) => item.anchor_id === topicOrigin.anchor) : [];
    const segment = matches.length === 1 ? matches[0] : undefined;
    return { valid, ambiguous: matches.length > 1, segment, entry: topicOrigin.entry };
  }, [current, lines, session.id, topicOrigin]);
  const returnEntry = useRef<string | null>(null);
  useLayoutEffect(() => {
    const entry = returnEntry.current;
    if (panelName !== "时间轴" || !entry) return;
    returnEntry.current = null;
    const button = Array.from(
      chronology.current?.querySelectorAll<HTMLButtonElement>("[data-topic-entry]") ?? [],
    ).find((item) => item.dataset.topicEntry === entry);
    button?.scrollIntoView({ block: "nearest" });
    button?.focus({ preventScroll: true });
  }, [panelName]);
  const shouldLocate =
    openPanel !== "时间轴" &&
    openPanel !== "总结" &&
    (taskStart !== null || taskSequence !== null) &&
    !search.trim();
  const [sliceStatus, setSliceStatus] = useState<
    "checking" | "pending" | "paused" | "missing" | "done"
  >(origin?.pending ? "checking" : shouldLocate ? "pending" : "done");
  // 连续补读分片时，来源失效也必须停止后续自动定位。
  if ((linked ? !linked.valid : origin?.issue) && sliceStatus !== "done") setSliceStatus("done");
  else if (sliceStatus === "checking" && !origin?.pending)
    setSliceStatus(shouldLocate ? "pending" : "done");
  const requestedCursors = useRef(new Set<string>());
  const lookupSource = linked ? linked.segment : taskSource;
  const lookupLine = useMemo(
    () => lookupSource && sentences.find((item) => item.sourceIds.includes(lookupSource.id)),
    [lookupSource, sentences],
  );
  // 显式跳转指向原分片，合句拆开后主引用可能不在句首。手选句仍按字位换稿。
  const clickedLine = useMemo(() => {
    if (!clicked) return;
    if (clicked.lookup) return lookupLine?.id;
    return editionSentence(clicked, raw, sentences, sources)?.id;
  }, [clicked, lookupLine, raw, sentences, sources]);
  const original = clicked?.lookup?.source;
  if (
    clicked &&
    ((!clickedLine && clicked.raw === raw) ||
      (original &&
        (clicked.lookup?.topic !== !!linked ||
          lookupSource?.id !== original.id ||
          lookupSource.anchor_id !== original.anchor_id ||
          lookupSource.raw_version_id !== original.raw_version_id ||
          (!clicked.raw && lookupSource.corrected_version_id !== original.corrected_version_id))))
  )
    setClickedLine(null);
  const transcriptPending = !!(
    loading?.transcript ||
    pagination?.busy ||
    pagination?.loadingMore ||
    pagination?.failed ||
    failures?.transcript ||
    nextPageFailed
  );
  // 已加载的主题原句可独立阅读，后续分页的失败不应阻止定位。
  const waitForSlice = linked && lookupSource ? !!loading?.transcript : transcriptPending;
  useEffect(() => {
    if (
      (sliceStatus !== "pending" && sliceStatus !== "paused") ||
      panelName !== "逐字稿" ||
      waitForSlice
    )
      return;
    const line = lookupLine;
    if (!line || !lookupSource) {
      if (raw && lookupSource?.corrected_version_id && !lookupSource.raw_text?.trim()) {
        // 原分片已经读到，继续翻页也不会补出缺少的原稿。
        setSliceStatus("missing");
        Array.from(transcript.current?.getElementsByTagName("article") ?? [])
          .find((item) => item.dataset.segmentId === lookupSource.id)
          ?.scrollIntoView({ block: "center" });
        return;
      }
      if (!hasMore || linked?.ambiguous) setSliceStatus("missing");
      else if (sliceStatus === "paused") return;
      else if (!pagination?.cursor || requestedCursors.current.size >= maxSliceLookupPages)
        setSliceStatus("paused");
      else if (!requestedCursors.current.has(pagination.cursor)) {
        requestedCursors.current.add(pagination.cursor);
        pagination.load();
      }
      return;
    }
    setSliceStatus("done");
    setClickedLine({
      line,
      raw,
      lookup: { topic: !!linked, source: lookupSource },
    });
    const row = Array.from(transcript.current?.getElementsByTagName("article") ?? []).find(
      (item) => item.dataset.segmentId === line.id,
    );
    row?.scrollIntoView({ block: "center" });
    if (linked) row?.querySelector<HTMLElement>("[data-source]")?.focus({ preventScroll: true });
  }, [
    hasMore,
    pagination,
    panelName,
    sliceStatus,
    lookupLine,
    lookupSource,
    waitForSlice,
    linked,
    raw,
  ]);

  function topicStatus() {
    if (!linked?.valid) return "时间轴已更新，无法返回原主题";
    if (linked.ambiguous) return "关联分片不唯一，无法定位";
    if (raw && lookupSource?.corrected_version_id && !lookupSource.raw_text?.trim())
      return "关联原稿暂不可用，可切换校对稿";
    if (sliceStatus === "pending")
      return pagination?.failed || failures?.transcript || nextPageFailed
        ? "关联分片读取失败"
        : "正在查找关联分片";
    if (!lookupLine && (sliceStatus === "missing" || (!hasMore && !transcriptPending)))
      return "未找到关联分片";
    return lookupLine && lookupLine.id === clickedLine ? "已定位关联分片" : "来自时间轴";
  }
  const keyword = search.trim();
  const searchMore = !!keyword && (!linked || transcriptHold === "inspect");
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
  const resultIndex = useMemo(() => {
    if (typeof resultId === "string")
      return Math.max(
        0,
        results.findIndex((hit) => hit.key === resultId),
      );
    if (!resultId) return 0;
    const exact = editionSearchHit(resultId, keyword, raw, sentences, sources);
    if (exact) {
      const index = results.findIndex(
        (hit) => hit.lineId === exact.lineId && hit.occurrence === exact.occurrence,
      );
      if (index >= 0) return index;
    }
    const mapped = editionSentence(resultId, raw, sentences, sources);
    const same = results.findIndex(
      (hit) => hit.lineId === mapped?.id && hit.occurrence === resultId.occurrence,
    );
    return same >= 0
      ? same
      : Math.max(
          0,
          results.findIndex((hit) => hit.lineId === mapped?.id),
        );
  }, [resultId, results, keyword, raw, sentences, sources]);
  const result = results[resultIndex];
  // 迟到的修订可能在当前命中之前插入文字，继续保留当前命中。
  if (result && result.key !== resultId) setResultId(result.key);
  const searchIncomplete =
    !!keyword &&
    (hasMore || !!loading?.transcript || !!pagination?.failed || !!failures?.transcript);
  const player = useRef<HTMLDivElement>(null);
  const currentLineId = clickedLine ?? undefined;
  const playingLineId = playback ? playingLine : undefined;

  const pause = useCallback(() => {
    setRead((snapshot) => snapshot ?? new Set(lines.map((line) => line.id)));
  }, [lines]);

  const reviewPlayback = useCallback(
    (reason?: "seek") => {
      pause();
      if (reason === "seek") {
        setSliceStatus("done");
        setClickedLine(null);
      }
    },
    [pause],
  );

  function switchPanel(name: typeof panelName) {
    setTopicOrigin(undefined);
    if (origin?.pending) openedPanel.current = true;
    setSliceStatus("done");
    setPanelName(name);
    const tab = name === "总结" ? summaryTab : name === "逐字稿" ? transcriptTab : timelineTab;
    tab.current?.focus({ preventScroll: true });
  }

  function openTopicTranscript(topic: Topic) {
    const anchor = topic.anchor_ids[0];
    if (!current || !anchor) return;
    resume.cancel();
    pause();
    holdTranscript("manual");
    setTimelineHold(true);
    setClickedLine(null);
    setMissingRow(null);
    requestedCursors.current.clear();
    switchPanel("逐字稿");
    setTopicOrigin({
      sessionId: session.id,
      version: current.version_id,
      entry: topic.entry_key,
      anchor,
    });
    setSliceStatus("pending");
  }

  function changeSearch(value: string) {
    if (origin?.pending) openedPanel.current = true;
    setSliceStatus("done");
    if (!keyword && value.trim())
      restoreSearch.current = { top: transcript.current?.scrollTop ?? 0 };
    if (!value.trim() && result && restoreSearch.current) restoreSearch.current.id = result.lineId;
    pause();
    holdTranscript(value.trim() ? "inspect" : "manual");
    setMissingRow(null);
    setSearch(value);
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
      setSliceStatus("done");
      holdTranscript("inspect");
      setResultId(hit.key);
    }
  }

  const root = useRef<HTMLDivElement>(null);
  const { splitLayout, splitPercent, narrow, separatorHandlers } = useWorkbenchSplit(root);
  const reading = useReading();
  const showPlayback = useCallback(
    (ms: number) => {
      setSliceStatus("done");
      setClickedLine(null);
      pause();
      seek(ms, true);
    },
    [pause, seek],
  );

  const lineTargets = useMemo(() => {
    const targets = new Map<number, number>();
    for (const line of sentences) {
      const target = readingTarget(playback, line);
      if (target !== null) targets.set(line.start_ms, target);
    }
    return targets;
  }, [sentences, playback]);
  const canSeekLine = useCallback((ms: number) => lineTargets.has(ms), [lineTargets]);
  const selectLine = useCallback(
    (line: ReadingSentence) => {
      setSliceStatus("done");
      pause();
      const target = lineTargets.get(line.start_ms);
      const playable = target !== undefined && target < line.end_ms;
      setClickedLine(playable ? null : { line, raw });
      if (keyword && keywordPattern(keyword).test(line.text) && result?.lineId !== line.id) {
        setResultId(`${line.id}:0`);
      }
      if (playable) {
        preferredPlaybackLine.current = { line, raw };
        setPlayingLine(line.id);
        seek(target, true);
      } else holdTranscript("inspect");
    },
    [pause, lineTargets, keyword, seek, result?.lineId, holdTranscript, raw],
  );

  const unseen = read ? lines.filter((line) => !read.has(line.id)).length : 0;

  function resetReview() {
    setSliceStatus("done");
    restoreSearch.current = null;
    resumeTranscript();
    setMissingRow(null);
    setClickedLine(null);
    setSearch("");
  }
  const resume = useTranscriptResume({
    tab: tab === "/live/" + session.id ? tab : null,
    content: session.content_id,
    savedTop: savedTranscriptScroll,
    root,
    panel: transcript,
    active: panelName === "逐字稿",
    interrupted: !!(
      origin ||
      openPanel ||
      keyword ||
      composing ||
      taskStart !== null ||
      taskSequence !== null
    ),
    pending: !!(loading?.transcript || pagination?.busy || pagination?.loadingMore),
    failed: !!(failures?.transcript || pagination?.failed || nextPageFailed),
    hasMore,
    pagination,
    hold: holdTranscript,
    scroll: scrollPanel,
  });
  const flushReadingScroll = useCallback(() => {
    if (tab === null) return;
    for (const [key, value] of pendingReadingScroll.current)
      useLayoutStore.getState().setTabValue(tab, key, value);
    pendingReadingScroll.current.clear();
  }, [tab]);
  function saveReadingScroll(key: string, top: number) {
    if (tab === null) return;
    pendingReadingScroll.current.set(key, JSON.stringify(top));
    if (key === "live.reading.transcriptScroll") {
      const anchor =
        top > 0 ? transcriptAnchor(transcript.current, session.content_id, original?.id) : null;
      pendingReadingScroll.current.set(transcriptAnchorKey, JSON.stringify(anchor));
    }
    if (readingScrollTimer.current !== null) return;
    readingScrollTimer.current = window.setTimeout(() => {
      readingScrollTimer.current = null;
      flushReadingScroll();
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
        !composing &&
        transcriptHoldRef.current === null &&
        (!within || rect.top > bounds.top + readingTop + 1)
      ) {
        scrollPanel(panel, panel.scrollTop + rect.top - bounds.top - readingTop);
        setPlaybackOutside(false);
      } else setPlaybackOutside(!within);
    },
    [panelName, scrollPanel, composing],
  );

  function followTranscript() {
    resume.cancel();
    setSliceStatus("done");
    setClickedLine(null);
    setMissingRow(null);
    resumeTranscript();
    saveReadingScroll("live.reading.transcriptScroll", 0);
    syncTranscript(true);
    transcript.current?.focus({ preventScroll: true });
  }

  function holdManualReading() {
    resume.cancel();
    setSliceStatus("done");
    pause();
    if (!(keyword && transcriptHoldRef.current === "inspect")) holdTranscript("manual");
  }

  function switchEdition(next: Edition) {
    if (next === edition) return;
    // 切换文字只接管阅读位置，不通过播放器重新定位。
    resume.cancel();
    pause();
    holdTranscript("manual");
    setSliceStatus("done");
    setMissingRow(null);
    if (raw !== (next === "raw")) {
      const line = result && sentences.find((item) => item.id === result.lineId);
      setResultId(line ? { line, raw, occurrence: result.occurrence } : null);
      restoreSearch.current = null;
    }
    setEdition(next);
  }

  function reviewScroll({ currentTarget: panel }: React.UIEvent<HTMLDivElement>) {
    const last = autoScroll.current.get(panel);
    autoScroll.current.delete(panel);
    if (last === panel.scrollTop || panel.hasAttribute("data-searching")) return;
    const distance = panel.scrollHeight - panel.scrollTop - panel.clientHeight;
    const isTranscript = panel === transcript.current;
    if (isTranscript) {
      holdManualReading();
      syncTranscript(false);
    } else {
      setTimelineHold(true);
      syncTopic(false);
    }
    saveReadingScroll(
      isTranscript ? "live.reading.transcriptScroll" : "live.reading.timelineScroll",
      distance > 24 ||
        (isTranscript && (hasMore || (session.ended_at && (pagination?.count ?? 0) > 1)))
        ? panel.scrollTop
        : 0,
    );
  }

  useEffect(
    () => () => {
      if (readingScrollTimer.current !== null) window.clearTimeout(readingScrollTimer.current);
      flushReadingScroll();
    },
    [flushReadingScroll],
  );

  const restoredTimeline = useRef(false);
  useLayoutEffect(() => {
    const timelinePanel = chronology.current;
    if (
      tab !== null &&
      !restoredTimeline.current &&
      initialTimelineScroll.current > 0 &&
      timelinePanel &&
      timelinePanel.scrollHeight > timelinePanel.clientHeight
    ) {
      if (!timelinePanel.hasAttribute("data-searching"))
        scrollPanel(timelinePanel, initialTimelineScroll.current);
      restoredTimeline.current = true;
    }
  }, [tab, topics.length, panelName, scrollPanel]);

  useLayoutEffect(() => {
    if (session.ended_at || replaying) return;
    const transcriptPanel = transcript.current;
    if (
      transcriptPanel &&
      panelName === "逐字稿" &&
      !read &&
      !hasMore &&
      !playingLine &&
      !needsPlaybackPage &&
      !transcriptHold &&
      !keyword &&
      !composing
    ) {
      scrollPanel(transcriptPanel, transcriptPanel.scrollHeight);
    }
    const timelinePanel = chronology.current;
    if (panelName === "时间轴" && timelinePanel && !timelineHold && !playingTopic)
      scrollPanel(timelinePanel, timelinePanel.scrollHeight);
  }, [
    read,
    hasMore,
    timelineHold,
    playingTopic,
    segments,
    current,
    panelName,
    session.ended_at,
    replaying,
    playingLine,
    needsPlaybackPage,
    transcriptHold,
    keyword,
    composing,
    scrollPanel,
  ]);

  // 暂停时拖动进度条也会报告位置。手动阅读期只刷新高亮和返回按钮。
  useLayoutEffect(() => {
    syncTranscript(transcriptHold === null);
  }, [syncTranscript, playingLine, paragraphs, transcriptHold, loading?.transcript]);

  useEffect(() => {
    const panel = transcript.current;
    if (panelName !== "逐字稿" || !panel || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => syncTranscript(transcriptHold === null));
    observer.observe(panel);
    return () => observer.disconnect();
  }, [syncTranscript, panelName, transcriptHold]);

  // 目标时间超过当前分页范围时复用现有游标；搜索仍拥有各自的分页控制权。
  useEffect(() => {
    if (!needsPlaybackPage) {
      lastPlaybackCursor.current = null;
      return;
    }
    if (
      panelName !== "逐字稿" ||
      sliceStatus === "pending" ||
      sliceStatus === "paused" ||
      transcriptHold ||
      !pagination?.cursor ||
      pagination.busy ||
      pagination.failed ||
      lastPlaybackCursor.current === pagination.cursor
    )
      return;
    lastPlaybackCursor.current = pagination.cursor;
    pagination.load();
  }, [needsPlaybackPage, panelName, transcriptHold, pagination, sliceStatus]);

  const [topicOutside, setTopicOutside] = useState(false);
  const syncTopic = useCallback(
    (follow: boolean) => {
      const panel = chronology.current;
      const row = panel?.querySelector('[aria-current="time"]');
      if (!panel?.clientHeight || !row || panelName !== "时间轴") {
        setTopicOutside(false);
        return;
      }
      const bounds = panel.getBoundingClientRect();
      const rect = row.getBoundingClientRect();
      const outside = rect.bottom <= bounds.top || rect.top >= bounds.bottom;
      if (follow && (rect.top < bounds.top || rect.bottom > bounds.bottom)) {
        scrollPanel(
          panel,
          panel.scrollTop + rect.top - bounds.top - Math.max(0, (bounds.height - rect.height) / 4),
        );
        setTopicOutside(false);
      } else setTopicOutside(outside);
    },
    [panelName, scrollPanel],
  );

  useLayoutEffect(() => {
    const panel = chronology.current;
    syncTopic(
      !!playingTopic &&
        !timelineHold &&
        (document.activeElement === panel || !panel?.contains(document.activeElement)),
    );
    if (!panel || panelName !== "时间轴" || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => syncTopic(false));
    observer.observe(panel);
    return () => observer.disconnect();
  }, [playingTopic, timelineHold, panelName, syncTopic, topics, playback]);

  useLayoutEffect(() => {
    if (request.reveal) player.current?.scrollIntoView({ block: "nearest" });
  }, [request]);
  useLayoutEffect(() => {
    const panel = transcript.current;
    if (!panel || panelName !== "逐字稿" || composing) return;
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
  }, [keyword, resultId, panelName, composing, transcriptHold, scrollPanel, syncTranscript]);

  const compact = !lines.length && !topics.length && !listGaps.topics.length && !missingRow;

  const followLine =
    !!playingLineId || (needsPlaybackPage && !!pagination?.cursor && !pagination.failed);
  const latest = !session.ended_at && !replaying;
  const latestLine =
    latest && !hasMore && !needsPlaybackPage && !keyword && !!lines.length && !failures?.transcript;
  const latestTopic = latest && !!topics.length && !failures?.timeline;
  const readingMode =
    panelName === "逐字稿" && lines.length
      ? followLabel(!!transcriptHold, followLine, latestLine && !read)
      : panelName === "时间轴" && topics.length
        ? followLabel(timelineHold, !!playingTopic, latestTopic)
        : null;

  const resource =
    openPanel === "总结" ? "summary" : openPanel === "时间轴" ? "timeline" : "transcript";
  const versionMessage = origin?.task
    ? failures?.[resource]
      ? "直播资料读取失败，暂时无法核对版本。"
      : loading?.[resource] || (!linked && sliceStatus === "pending" && !taskSource && hasMore)
        ? "正在核对任务结果版本…"
        : taskVersionMessage(origin.task, session, taskSource, current, summary)
    : undefined;

  return (
    <div className={cn("@container min-h-0 flex-1", origin && "flex flex-col gap-2")}>
      {origin && <TaskResultNotice origin={origin} message={versionMessage} />}
      <div
        ref={splitLayout}
        style={{ "--split-left": `${splitPercent}%` } as React.CSSProperties}
        className="grid min-w-0 grid-cols-1 gap-x-4 gap-y-3 @[48rem]:h-full @[48rem]:min-h-[26rem] @[48rem]:grid-cols-[minmax(18rem,var(--split-left))_0.75rem_minmax(22rem,1fr)] @[48rem]:grid-rows-[minmax(0,1fr)] @[48rem]:gap-x-0 @[48rem]:gap-y-0"
      >
        <div
          ref={hasVideo ? measurePlayer : undefined}
          className={cn("min-w-0 @[48rem]:col-start-3", hasVideo && "live-player self-start z-10")}
        >
          {(loading?.playback || awaitingTarget) && (
            <div className="surface-panel flex items-center px-4 py-3">
              <InlineLoading label={origin?.pending ? "正在核对定位信息" : "正在读取录像索引"} />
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
          {playback && !awaitingTarget && (
            <div ref={player} className="scroll-my-3">
              {taskStart !== null && taskPosition === null && request.revision === 0 && (
                <p role="status" className="mb-2 rounded-md bg-warning/10 p-2 text-xs text-warning">
                  任务分片起点 {offset(taskStart, true)} 暂无可用录像，未定位。
                </p>
              )}
              <Playback
                title={liveTitle(session)}
                narrow={narrow}
                topics={topicPlayback.markers}
                subtitle={subtitle}
                indexFailure={failures?.playback}
                key={request.revision}
                playback={playback}
                start={request.ms ?? taskPosition}
                startPlaying={request.play}
                startMuted={request.muted}
                onReview={reviewPlayback}
                onLive={() => {
                  if (!transcriptHoldRef.current) resetReview();
                }}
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
            "surface-panel relative min-w-0 rounded-lg @[48rem]:col-start-1 @[48rem]:row-start-1 @[48rem]:h-auto @[48rem]:min-h-0",
            compact ? "h-64" : "h-[clamp(28rem,68dvh,46rem)]",
            hasVideo &&
              "@max-[48rem]:h-[max(15rem,calc(var(--reading-space,calc(100dvh_-_11rem))_-_var(--detail-height,0px)_-_var(--player-height,clamp(15rem,56.25cqw,68vh))))]",
          )}
        >
          <div className="absolute inset-0 mx-auto flex max-w-4xl flex-col overflow-clip rounded-lg">
            <ContentTabs
              aria-label="切换工作区"
              className="reading-tabs @container/reader bg-surface px-2 pt-3.5 pb-2"
              onKeyDown={(event) => {
                if (event.key === "Home") switchPanel(panels[0] ?? defaultReadingPanel);
                else if (event.key === "End") switchPanel(panels.at(-1) ?? defaultReadingPanel);
                else if (event.key === "ArrowLeft" || event.key === "ArrowRight")
                  switchPanel(
                    panels[
                      (panels.indexOf(panelName) +
                        (event.key === "ArrowRight" ? 1 : -1) +
                        panels.length) %
                        panels.length
                    ] ?? defaultReadingPanel,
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
              {readingMode && (
                <span
                  role="status"
                  aria-label="阅读模式"
                  className="ml-auto self-center px-2 text-xs text-secondary @max-[22rem]/reader:sr-only"
                >
                  {readingMode}
                </span>
              )}
            </ContentTabs>
            {ended && (
              <section
                aria-label="整场总结"
                className={
                  panelName === "总结"
                    ? "flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-contain"
                    : "hidden"
                }
              >
                {failures?.summary && <div className="p-4">{failures.summary}</div>}
                {loading?.summary ? (
                  <div className="px-4 pt-1 sm:px-6">
                    <TextSkeleton label="正在读取整场总结" />
                  </div>
                ) : !summary && !failures?.summary && session.analysis_progress ? (
                  <SummaryStatus
                    progress={session.analysis_progress}
                    sessionId={session.id}
                    openTimeline={topics.length > 0 ? () => switchPanel("时间轴") : undefined}
                  />
                ) : !summary ? (
                  failures?.summary ? null : (
                    <ReadingPlaceholder
                      icon={FileText}
                      title="暂无下播整场总结"
                      description="生成后，可查看核心结论和专题详解。"
                    >
                      {topics.length > 0 ? (
                        <Button
                          variant="primary"
                          size="compact"
                          onClick={() => switchPanel("时间轴")}
                        >
                          查看时间轴 <ArrowRight aria-hidden />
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
                    panel={summaryPanel}
                    active={panelName === "总结"}
                    key={summary.version}
                    summary={summary}
                    liveTitle={liveTitle(session)}
                  />
                )}
              </section>
            )}
            {panelName !== "总结" && (
              <SelectionActions
                key={[session.id, session.content_id, panelName, edition].join(":")}
                root={panelName === "逐字稿" ? transcript : chronology}
                revision={panelName === "逐字稿" ? rows : topics}
                onSelection={
                  panelName === "逐字稿" ? holdManualReading : () => setTimelineHold(true)
                }
                id={session.id}
              />
            )}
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
                {linked && (
                  <div className="flex items-center justify-between gap-1 text-xs text-muted">
                    <span role="status">{topicStatus()}</span>
                    <Button
                      size="compact"
                      className="pointer-coarse:min-h-11"
                      onClick={() => {
                        if (linked.valid) returnEntry.current = linked.entry;
                        switchPanel("时间轴");
                      }}
                    >
                      {linked.valid ? "返回原主题" : "查看当前时间轴"}
                    </Button>
                  </div>
                )}
                {(hasCorrections || edition !== "corrected") && (
                  <div className="space-y-1">
                    <SegmentedControl
                      label="逐字稿版本"
                      options={editions}
                      value={edition}
                      onChange={switchEdition}
                      className="grid w-full grid-cols-3 [&_button]:px-1 pointer-coarse:[&_button]:min-h-11"
                    />
                    {edition === "corrected" && mixed && (
                      <p className="px-1 text-xs text-muted">未校对的部分显示原稿。</p>
                    )}
                    {missingRaw && (
                      <p role="status" className="px-1 text-xs text-muted">
                        部分原稿暂不可用，搜索和复制仅包含可用原稿。
                      </p>
                    )}
                    {edition === "compare" && (
                      <p className="px-1 text-xs text-muted">
                        搜索和复制以校对稿为准，待核对的候选词未写入正文。
                      </p>
                    )}
                  </div>
                )}
                {(lines.length > 0 || hasMore || !!search) && (
                  <ReadingSearch
                    label="逐字稿"
                    searchInput={searchInput}
                    search={search}
                    changeSearch={changeSearch}
                    clearSearch={clearSearch}
                    moveResult={moveResult}
                    current={result ? resultIndex + 1 : 0}
                    count={results.length}
                    composing={composing}
                    setComposing={setComposing}
                  >
                    {sentences.length > 0 && (
                      <TranscriptCopy
                        className="-mr-1"
                        label={
                          raw
                            ? hasMore || pagination?.failed
                              ? "已加载的可用原稿"
                              : missingRaw
                                ? "可用原稿"
                                : "整场原稿"
                            : hasMore || pagination?.failed
                              ? "已加载逐字稿"
                              : "整场逐字稿"
                        }
                        lines={copyLines}
                      />
                    )}
                  </ReadingSearch>
                )}
                {listGaps.hasEmpty && !loading?.transcript && (
                  <Switch
                    label="显示无文字时段"
                    checked={showEmpty}
                    onChange={(checked) => setShowEmptyFor(checked ? session.id : null)}
                    className="max-w-full px-1 text-xs text-secondary pointer-coarse:min-h-11"
                  >
                    显示无文字时段
                  </Switch>
                )}
                {!linked && resume.notice && (
                  <p role="status" className="px-1 text-xs text-muted">
                    {resume.notice}
                  </p>
                )}
                {!linked &&
                  sliceStatus === "missing" &&
                  !taskSource &&
                  !transcriptPending &&
                  !hasMore && (
                    <p role="status" className="px-1 text-xs text-muted">
                      无法确认任务对应的文字，已打开本场逐字稿。
                    </p>
                  )}
                {sliceStatus === "paused" && hasMore && !transcriptPending && (
                  <p role="status" className="px-1 text-xs text-muted">
                    已暂停自动加载。手动加载更多逐字稿可继续定位。
                  </p>
                )}
                {keyword && !composing && !result && !searchIncomplete && (
                  <p role="status" className="px-1 text-xs text-muted">
                    {missingRaw ? "可用原稿中未找到匹配内容" : "没有找到匹配的内容"}
                  </p>
                )}
              </div>
              {searchMore && !composing && hasMore && pagination && (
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
                  edition={edition}
                  sources={sources}
                  sentences={sentences}
                  onEditionPosition={(top) =>
                    saveReadingScroll("live.reading.transcriptScroll", top)
                  }
                  panel={transcript}
                  onAutoScroll={recordAutoScroll}
                  onManualScroll={holdManualReading}
                  onMissing={setMissingRow}
                  onScroll={reviewScroll}
                  reviewFilter={read ? keyword : null}
                  keepVisibleId={result?.lineId ?? currentLineId}
                >
                  {loading?.transcript && <TextSkeleton label="正在加载分片" />}
                  {withGaps(
                    rows,
                    loading?.transcript ? [] : listGaps.transcript,
                    (paragraph) =>
                      "missing" in paragraph ? (
                        <article
                          key={paragraph.missing}
                          data-segment-id={paragraph.missing}
                          data-source-segment-ids={paragraph.missing}
                          data-source-char-start={0}
                          className="my-2 rounded-md bg-surface-muted px-3 py-2 text-xs text-secondary"
                        >
                          {offset(paragraph.start_ms - (playback?.origin_ms ?? 0))} · 原稿暂不可用
                        </article>
                      ) : (
                        <Fragment key={paragraph.lines[0]?.id}>
                          <TranscriptParagraph
                            lines={paragraph.lines}
                            origin={playback?.origin_ms ?? 0}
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
                              !composing &&
                              paragraph.lines.some((line) => line.id === result?.lineId)
                                ? result
                                : undefined
                            }
                            onSelect={selectLine}
                            canSeek={canSeekLine}
                          />
                          {comparisons?.has(paragraph) && (
                            <TranscriptChanges lines={comparisons.get(paragraph) ?? []} />
                          )}
                        </Fragment>
                      ),
                    playback?.origin_ms,
                    (gap) => {
                      const target = readingTarget(playback, gap);
                      return target === null ? undefined : () => showPlayback(target);
                    },
                  )}
                  {!loading?.transcript &&
                  !keyword &&
                  !hasMore &&
                  !lines.length &&
                  !failures?.transcript &&
                  !pagination?.failed &&
                  !missingRow ? (
                    <ReadingPlaceholder
                      icon={AudioLines}
                      sessionId={session.id}
                      stage={session.stage_health?.find((s) => s.kind === "live_segment.asr")}
                      title={transcriptUnavailable ? "未形成可用逐字稿" : "暂无逐字稿"}
                      description={
                        transcriptUnavailable
                          ? "已登记的音频没有形成可用文字，可能为静音、空识别或分片未完成。"
                          : hasVideo
                            ? "可以先通过播放器回看本场录像。"
                            : "转写完成后，可在这里阅读和搜索原文。"
                      }
                    >
                      {topics.length > 0 && (
                        <Button
                          variant="primary"
                          size="compact"
                          onClick={() => switchPanel("时间轴")}
                        >
                          查看时间轴 <ArrowRight aria-hidden />
                        </Button>
                      )}
                    </ReadingPlaceholder>
                  ) : null}
                </TranscriptPanel>
                {panelName === "逐字稿" &&
                  ((playbackOutside && followLine) ||
                    (transcriptHold && (followLine || latestLine))) && (
                    <ResumeReading latest={!followLine} onClick={followTranscript} />
                  )}
              </div>
              {nextPageFailed && failures?.transcript && (
                <div className="border-t border-border p-3">{failures.transcript}</div>
              )}
              {!searchMore && hasMore && pagination && !pagination.failed && (
                <div className="border-t border-border p-2">
                  <Button
                    className="w-full"
                    variant="ghost"
                    disabled={pagination.busy}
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
              {failures?.timeline && <div className="p-4">{failures.timeline}</div>}
              <SearchableReading
                panel={chronology}
                onInspect={() => setTimelineHold(true)}
                active={panelName === "时间轴"}
                label="时间轴"
                revision={topics}
                enabled={!!topics.length}
                copy={
                  <CopyValue
                    compact
                    label="整场时间轴"
                    onBlocked={setManualTimeline}
                    value={() =>
                      topics
                        .map((t) =>
                          [
                            t.start_ms === null
                              ? ""
                              : offset(t.start_ms - (playback?.origin_ms ?? 0)),
                            t.heading,
                            t.summary,
                          ]
                            .filter(Boolean)
                            .join("\n"),
                        )
                        .join("\n\n")
                    }
                  />
                }
              >
                <ManualCopy text={manualTimeline} close={() => setManualTimeline(null)} />
                <div className="relative flex min-h-0 flex-1 flex-col">
                  <div
                    ref={chronology}
                    onWheel={() => setTimelineHold(true)}
                    onTouchMove={() => setTimelineHold(true)}
                    onKeyDown={(event) => {
                      if (
                        event.target === event.currentTarget &&
                        ["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(
                          event.key,
                        )
                      )
                        setTimelineHold(true);
                    }}
                    onScroll={reviewScroll}
                    tabIndex={0}
                    className="app-scrollbar min-h-36 flex-1 overflow-y-auto overscroll-contain px-2.5 pt-1 pb-3 empty:hidden focus-visible:-outline-offset-2 @[48rem]:min-h-0"
                  >
                    {loading?.timeline ? (
                      <TextSkeleton label="正在读取时间轴" />
                    ) : (
                      !failures?.timeline &&
                      !listGaps.topics.length &&
                      !topics.length && (
                        <ReadingPlaceholder
                          icon={ListTree}
                          sessionId={session.id}
                          stage={session.stage_health?.find((s) => s.kind === "live.topics")}
                          title={
                            transcriptUnavailable
                              ? "未生成时间轴"
                              : current
                                ? "暂无时间轴主题"
                                : timeline === null
                                  ? "时间轴尚未生成"
                                  : "时间轴数据不可用"
                          }
                          description={
                            transcriptUnavailable
                              ? "本场没有可用于生成主题时间轴的逐字稿，请查看 AI 处理进度中的转写状态。"
                              : timeline === null && !session.ended_at
                                ? "直播期间约每 3～5 分钟生成一次主题更新。"
                                : "主题生成后，可按时间查看内容摘要。"
                          }
                        >
                          {lines.length > 0 && (
                            <Button
                              variant="primary"
                              size="compact"
                              onClick={() => switchPanel("逐字稿")}
                            >
                              查看逐字稿 <ArrowRight aria-hidden />
                            </Button>
                          )}
                        </ReadingPlaceholder>
                      )
                    )}
                    {withGaps(
                      topics,
                      listGaps.topics,
                      (topic) => {
                        const target = topicPlayback.targets.get(topic.entry_key);
                        return (
                          <TimelineRow
                            key={topic.entry_key}
                            origin={playback?.origin_ms ?? 0}
                            topic={topic}
                            onTranscript={openTopicTranscript}
                            playing={!!playback && topic.entry_key === playingTopic}
                            onSeek={target === undefined ? undefined : () => showPlayback(target)}
                          />
                        );
                      },
                      playback?.origin_ms,
                    )}
                  </div>
                  {panelName === "时间轴" &&
                    ((topicOutside && !!playingTopic) ||
                      (timelineHold && (!!playingTopic || latestTopic))) && (
                      <ResumeReading
                        latest={!playingTopic}
                        onClick={() => {
                          saveReadingScroll("live.reading.timelineScroll", 0);
                          setTimelineHold(false);
                          if (!timelineHold) syncTopic(true);
                          chronology.current?.focus({ preventScroll: true });
                        }}
                      />
                    )}
                </div>
              </SearchableReading>
            </section>
          </div>
        </div>
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="调整逐字稿与播放器宽度"
          tabIndex={0}
          title="拖动调整宽度；方向键微调；Home 或双击恢复默认"
          {...separatorHandlers}
          className="group relative hidden min-h-0 cursor-col-resize touch-none items-stretch justify-center select-none @[48rem]:col-start-2 @[48rem]:row-start-1 @[48rem]:flex"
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
      </div>
    </div>
  );
}
