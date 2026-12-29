import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import type { CredentialPlatform } from "../../api/credentials";
import { listLive } from "../../api/live";
import { ReadFailure } from "../../components/ReadFailure";
import { Button } from "../../components/ui/button";
import { Select } from "../../components/ui/select";
import { platformNames } from "../../lib/platformAuthorization";
import { formatBeijingTime } from "../../lib/utils";
import { CleanupResult } from "../live/CleanupPreview";
import { PollRecords } from "../live/PollHistory";

// 只在用户要求预览或查记录时取场次；场次范围沿用直播页的可见性检查。
export function SessionLookup({ platform }: { platform?: CredentialPlatform }) {
  const [selected, setSelected] = useState("");
  const sessions = useInfiniteQuery({
    queryKey: ["live", "settings-sessions", platform ?? "all"],
    queryFn: async ({ signal, pageParam }) => {
      const page = await listLive(
        pageParam,
        signal,
        platform ? { platform, limit: 25 } : { limit: 25 },
      );
      if (platform && page.items.some((item) => item.platform !== platform)) {
        throw new Error("直播场次与平台不匹配");
      }
      return page;
    },
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    retry: false,
  });
  if ((sessions.isError && !sessions.isFetchNextPageError) || sessions.isPaused)
    return (
      <ReadFailure
        name="直播场次"
        retry={() => void sessions.refetch()}
        retrying={sessions.isFetching}
      />
    );
  if (!sessions.data) return <p role="status">正在查找场次…</p>;
  const items = sessions.data.pages.flatMap((page) => page.items);
  if (!items.length) return <p className="text-secondary">没有可查看的直播场次。</p>;
  const session = items.find((item) => item.id === selected);
  return (
    <div className="space-y-3">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <label className="min-w-0 flex-1 basis-56">
          <span className="sr-only">选择直播场次</span>
          <Select
            className="w-full pointer-coarse:min-h-11"
            value={session?.id ?? ""}
            onChange={(event) => setSelected(event.target.value)}
          >
            <option value="">选择直播场次</option>
            {items.map((item) => (
              <option key={item.id} value={item.id}>
                {formatBeijingTime(item.started_at ?? item.detected_at)} ·{" "}
                {platformNames[item.platform]} ·{" "}
                {item.platform_nickname || item.creator_name || item.title || "直播"}
              </option>
            ))}
          </Select>
        </label>
        {sessions.isFetchNextPageError ? (
          <ReadFailure
            name="更早场次"
            retry={() => void sessions.fetchNextPage()}
            retrying={sessions.isFetchingNextPage}
          />
        ) : (
          sessions.hasNextPage && (
            <Button
              size="compact"
              loading={sessions.isFetchingNextPage}
              disabled={sessions.isFetching}
              onClick={() => void sessions.fetchNextPage()}
            >
              加载更早场次
            </Button>
          )
        )}
        {session && (
          <Button asChild size="compact">
            <Link
              to={"/live/" + session.id}
              state={{ noticeSession: session.id, noticePanel: "recording" }}
            >
              录制诊断
            </Link>
          </Button>
        )}
      </div>
      {session &&
        (platform ? (
          <PollRecords key={session.id} sessionId={session.id} ongoing={!session.ended_at} />
        ) : (
          <CleanupResult key={session.id} sessionId={session.id} />
        ))}
    </div>
  );
}
