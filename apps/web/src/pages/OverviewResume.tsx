import { useQuery } from "@tanstack/react-query";
import { BookOpen, ChevronRight } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { getLive } from "../api/live";
import { PanelHeading } from "../components/PanelHeader";
import { ReadFailure } from "../components/ReadFailure";
import { InlineLoading } from "../components/ui/skeleton";
import { formatBeijingTime } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { platform } from "./creatorConfig";
import { canReadSummary } from "./live/sessionPresentation";
import { liveTitle } from "./live/sessionTitle";
import {
  forgetVisit,
  lostAccess,
  noReading,
  recentReadings,
  type ReadingEntry,
} from "./live/useReadingVisit";

function ReadingRow({ entry }: { entry: ReadingEntry }) {
  const { isCurrentSession } = useSession();
  const detail = useQuery({
    queryKey: ["live", "detail", entry.id],
    queryFn: ({ signal }) => getLive(entry.id, signal),
    retry: false,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const session = detail.isSuccess && detail.isFetchedAfterMount ? detail.data : null;
  const replaced = !!session && !!entry.visit && session.content_id !== entry.visit.content;
  const unavailable = lostAccess(detail.error) || replaced || (!!session && noReading(session));
  useEffect(() => {
    if (unavailable && isCurrentSession()) forgetVisit(entry.path, entry.raw);
  }, [entry, unavailable, isCurrentSession]);
  if (unavailable)
    return (
      <p className="px-4 py-3 text-sm text-secondary">
        {replaced
          ? "原资料已更换，请在直播记录中查看当前内容。"
          : "一场直播已不可读，已移除本机续读入口。"}
      </p>
    );
  if (detail.isError)
    return (
      <div className="p-3">
        <ReadFailure
          name="续读记录"
          message="暂时无法核对阅读位置。"
          retry={() => void detail.refetch()}
          retrying={detail.isFetching}
        />
      </div>
    );
  if (!session) return <InlineLoading className="p-4" label="核对续读记录" />;
  const updated = entry.visit && entry.visit.revision !== session.revision;
  const panel = entry.panel === "总结" && !canReadSummary(session) ? "逐字稿" : entry.panel;
  const creator = session.creator_name || session.platform_nickname || "直播";
  const description = !entry.visit
    ? "旧记录未保存版本，打开当前内容"
    : updated
      ? "场次已更新，打开当前内容"
      : panel !== entry.panel
        ? "总结暂不可用，打开逐字稿"
        : entry.playback
          ? "回放位置已保存，进入后核对录像"
          : undefined;
  return (
    <Link to={entry.path} className="interactive-row flex min-h-11 items-center gap-2 px-4 py-3">
      <span className="min-w-0 flex-1 space-y-1">
        <span className="block truncate text-sm font-medium text-ink">{liveTitle(session)}</span>
        <span className="flex flex-wrap gap-x-2 text-xs leading-5 text-secondary">
          <span className="max-w-full truncate">
            {creator} · {platform[session.platform]}
          </span>
          {entry.visit && (
            <time className="tabular-nums" dateTime={new Date(entry.visit.opened).toISOString()}>
              上次打开 {formatBeijingTime(new Date(entry.visit.opened).toISOString()).slice(5, -3)}
            </time>
          )}
        </span>
        {description && (
          <span className="block text-xs leading-5 text-secondary">{description}</span>
        )}
      </span>
      <span className="flex shrink-0 items-center gap-1 text-xs text-accent">
        {panel ?? "查看直播"}
        <ChevronRight aria-hidden className="size-4" />
      </span>
    </Link>
  );
}

export function OverviewResume() {
  const [entries, setEntries] = useState<ReadingEntry[]>([]);
  useEffect(() => {
    // 离开的直播页在卸载时提交最后一次滚动。每次进入总览只核对一次前三条，不自动补扫旧记录。
    let active = true;
    queueMicrotask(() => {
      if (active) setEntries(recentReadings());
    });
    return () => {
      active = false;
    };
  }, []);
  if (!entries.length) return null;
  return (
    <section aria-label="继续阅读" className="surface-panel min-w-0 overflow-clip">
      <div className="flex items-center justify-between gap-2 px-4 py-3">
        <PanelHeading icon={BookOpen}>继续阅读</PanelHeading>
        <span className="text-xs text-muted">本机最近</span>
      </div>
      <ul className="divide-y divide-border border-t border-border">
        {entries.map((entry) => (
          <li key={entry.id}>
            <ReadingRow entry={entry} />
          </li>
        ))}
      </ul>
    </section>
  );
}
