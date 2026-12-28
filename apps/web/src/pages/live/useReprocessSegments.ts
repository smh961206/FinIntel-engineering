import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { ApiSchemas } from "../../api/client";
import { getTranscript } from "../../api/live";
import { useDebouncedValue } from "../../lib/useDebouncedValue";
import { offset } from "./playbackTime";
type Segment = ApiSchemas["TranscriptSegment"];
type Stage = ApiSchemas["LiveReprocessRequest"]["stage"];

export function segmentRange(row: Segment) {
  const label = (ms: number) => offset(ms, true).replace(/^00:/, "");
  return label(row.start_ms) + " – " + label(row.end_ms);
}

// 按录制原始时间定位，区间左闭右开。无冒号的数字仍可用来搜正文。
function timeAt(value: string) {
  const match = /^(?:(\d{1,3}):)?(\d{1,3}):([0-5]\d)(?:\.(\d{1,3}))?$/.exec(
    value.replaceAll("：", ":"),
  );
  if (!match || (match[1] && Number(match[2]) >= 60)) return null;
  return (
    ((Number(match[1] ?? 0) * 60 + Number(match[2])) * 60 + Number(match[3])) * 1000 +
    Number((match[4] ?? "").padEnd(3, "0"))
  );
}

export function textOf(row: Segment) {
  return row.corrected_version_id ? row.text.trim() : "";
}

export function unavailable(row: Segment, stage: Stage) {
  return stage === "correction" && !row.corrected_version_id;
}

export type ReprocessDraft = {
  stage: Exclude<Stage, "summary">;
  query: string;
  selected: string;
};

export function useReprocessSegments(
  contentId: string,
  stage: Stage,
  enabled: boolean,
  draft?: ReprocessDraft,
) {
  const [query, setQuery] = useState(draft?.query ?? "");
  const [selected, setSelected] = useState(draft?.selected ?? "");
  const term = query.trim().toLowerCase();
  const settled = useDebouncedValue(term);
  const at = timeAt(settled);
  const sequence = /^#\d+$/.test(term) ? Number(term.slice(1)) : null;
  const pages = useInfiniteQuery({
    queryKey: ["documents", contentId, "transcript", "reprocess", 1, at],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) =>
      getTranscript(contentId, pageParam, signal, "text", {
        part_no: 1,
        ...(at !== null && { from_ms: at, to_ms: at + 1 }),
      }),
    getNextPageParam: (page) => page.next_cursor,
    enabled,
    staleTime: 30_000,
  });
  const next = pages.data?.pages.at(-1)?.next_cursor;
  const repeat = !!next && pages.data?.pageParams.includes(next);
  const waiting = term !== settled && (at !== null || timeAt(term) !== null);
  const rows = waiting
    ? []
    : (pages.data?.pages ?? [])
        .flatMap((page) => page.items)
        .filter((row) => {
          if (row.part_no !== 1) return false;
          if (at !== null) return row.start_ms <= at && row.end_ms > at;
          if (sequence !== null) return row.sequence_no === sequence;
          return !term || textOf(row).toLowerCase().includes(term);
        });
  const segment = rows.find((row) => row.id === selected && !unavailable(row, stage));
  const { hasNextPage, fetchNextPage, isFetching, isError } = pages;
  const more = hasNextPage && !repeat && !isError && !(sequence !== null && rows.length > 0);
  // 搜索跨页自动续读。普通浏览只在接近列表尾部时再读一页。
  const searching = enabled && !!term && term === settled && more;
  useEffect(() => {
    if (searching && !isFetching) void fetchNextPage();
  }, [searching, isFetching, fetchNextPage]);
  return {
    rows,
    segment,
    query,
    term,
    setSelected,
    search(value: string) {
      setSelected("");
      setQuery(value);
    },
    loading: waiting || pages.isPending,
    error: isError || repeat,
    retry: () => (pages.isFetchNextPageError ? fetchNextPage() : pages.refetch()),
    more,
    isFetching,
    searching,
    fetchNextPage,
  };
}
