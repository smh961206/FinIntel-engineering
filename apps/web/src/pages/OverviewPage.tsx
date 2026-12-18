import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, ChevronRight, Radio, Search, X } from "lucide-react";
import { Link } from "react-router-dom";
import { useLiveMonitors } from "./useLiveMonitors";
import { liveSessionRows, useLiveSessions } from "./useLiveSessions";
import { PageHeader } from "../components/PageHeader";
import { Input } from "../components/ui/input";
import { Button } from "../components/ui/button";
import { RowSkeletons } from "../components/Loading";
import { ReadFailure } from "../components/ReadFailure";
import { Avatar, PlatformBadge } from "./creatorUi";
import { DetailBadge, SessionAvatar } from "./live/SessionInfo";
import { RecordingNotice } from "./live/RecordingNotice";
import { platform } from "./creatorConfig";
import { formatBeijingTime } from "../lib/utils";
import { offset } from "./live/playbackTime";
import type { ApiSchemas } from "../api/client";

type Session = ApiSchemas["LiveSession"];
type Monitor = ApiSchemas["LiveMonitor"];

function sourceKey(row: Pick<Session, "creator_id" | "platform">) {
  return row.creator_id + "/" + row.platform;
}

function matches(query: string, values: (string | null | undefined)[]) {
  return !query || values.some((value) => value?.toLocaleLowerCase("zh-CN").includes(query));
}

function AllLiveLink() {
  return (
    <Link
      to="/live"
      className="inline-flex shrink-0 items-center gap-1 text-xs text-accent hover:underline"
    >
      查看全部 <ArrowRight className="size-3.5" aria-hidden />
    </Link>
  );
}

function LiveCard({ monitor, session }: { monitor: Monitor; session: Session | undefined }) {
  return (
    <Link
      to={session ? "/live/" + session.id : "/live"}
      className="surface-panel group flex w-[min(15rem,80%)] shrink-0 snap-start flex-col gap-3 p-4 hover:border-accent/40 hover:bg-surface-muted"
    >
      <div className="flex items-center gap-2.5">
        <Avatar
          creator={{ id: monitor.creator_id, name: monitor.name, active: true }}
          accounts={[
            { id: monitor.account_id, creator_id: monitor.creator_id, platform: monitor.platform },
          ]}
        />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1">
            <span className="truncate font-semibold group-hover:text-accent">{monitor.name}</span>
            <span className="inline-flex shrink-0 [&_svg]:size-4 [&_svg]:rounded-[4px]">
              <PlatformBadge kind={monitor.platform} />
            </span>
          </div>
          <span className="flex items-center gap-1.5 text-xs text-success">
            <span className="size-1.5 rounded-full bg-red-500" aria-hidden /> 直播中
          </span>
        </div>
      </div>
      <div className="flex items-center justify-between gap-2 text-xs text-secondary">
        {session && session.recording_state !== "UNKNOWN" ? (
          <span className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
            <RecordingNotice session={session} summaryOnly />
            {session.recorded_ms > 0 && (
              <span className="tabular-nums">{offset(session.recorded_ms)}</span>
            )}
          </span>
        ) : session?.started_at ? (
          <time dateTime={session.started_at}>
            {formatBeijingTime(session.started_at).slice(11, 16)} 开播
          </time>
        ) : (
          <span>{session ? "查看场次" : "查看直播监控"}</span>
        )}
        <ChevronRight className="size-4 shrink-0 text-muted" aria-hidden />
      </div>
    </Link>
  );
}

export function OverviewPage() {
  const monitors = useLiveMonitors();
  const sessions = useLiveSessions();
  const [search, setSearch] = useState("");
  const [site, setSite] = useState<"all" | Session["platform"]>("all");
  const query = search.trim().toLocaleLowerCase("zh-CN");
  const rows = useMemo(() => liveSessionRows(sessions.data?.pages ?? []), [sessions.data]);
  const names = new Map(monitors.data?.map((monitor) => [sourceKey(monitor), monitor.name]));
  const nameFor = (row: Session) => row.creator_name ?? names.get(sourceKey(row)) ?? "直播场次";
  // 当前账号的确认开播状态决定直播区，只有实际存在的有效场次才链接到详情。
  const active = new Map<string, Session>();
  for (const row of rows) {
    const key = sourceKey(row);
    if (
      !active.has(key) &&
      row.session_state === "ACTIVE" &&
      !row.ended_at &&
      row.platform_state === "LIVE"
    )
      active.set(key, row);
  }
  const liveMonitors = (monitors.data ?? []).filter((monitor) => monitor.state === "LIVE");
  const featuredIds = new Set(liveMonitors.map((monitor) => active.get(sourceKey(monitor))?.id));
  const live = liveMonitors.filter((monitor) => {
    const session = active.get(sourceKey(monitor));
    return (
      (site === "all" || monitor.platform === site) &&
      matches(query, [
        monitor.name,
        platform[monitor.platform],
        monitor.platform,
        session?.id,
        session?.creator_name,
        session ? "#" + session.id : undefined,
      ])
    );
  });
  const groups = new Map<string, Session[]>();
  for (const row of rows) {
    if (
      featuredIds.has(row.id) ||
      (site !== "all" && row.platform !== site) ||
      !matches(query, [nameFor(row), platform[row.platform], row.platform, row.id, "#" + row.id])
    )
      continue;
    const date = formatBeijingTime(row.detected_at).slice(0, 10);
    const group = groups.get(date) ?? [];
    group.push(row);
    groups.set(date, group);
  }

  const sentinel = useRef<HTMLDivElement>(null);
  const { hasNextPage, isFetching, isFetchNextPageError, fetchNextPage } = sessions;
  useEffect(() => {
    if (
      !sentinel.current ||
      !hasNextPage ||
      isFetching ||
      isFetchNextPageError ||
      query ||
      site !== "all" ||
      typeof IntersectionObserver === "undefined"
    )
      return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting))
          void fetchNextPage({ cancelRefetch: false });
      },
      { rootMargin: "240px" },
    );
    observer.observe(sentinel.current);
    return () => observer.disconnect();
  }, [hasNextPage, isFetching, isFetchNextPageError, fetchNextPage, query, site]);

  return (
    <div className="@container mx-auto max-w-6xl space-y-6" data-testid="overview-page">
      <PageHeader description="浏览直播与近期记录" />
      <div className="relative">
        <Search
          className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted"
          aria-hidden
        />
        <Input
          type="search"
          aria-label="搜索总览"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="搜索博主、平台或场次"
          className="h-11 pl-10 pr-10 [&::-webkit-search-cancel-button]:hidden"
        />
        {search && (
          <button
            type="button"
            aria-label="清空搜索"
            onClick={() => setSearch("")}
            className="absolute right-2 top-1/2 grid size-8 -translate-y-1/2 place-items-center rounded-md text-muted hover:bg-surface-muted"
          >
            <X className="size-4" aria-hidden />
          </button>
        )}
      </div>

      {(live.length > 0 || monitors.isPending || monitors.isError) && (
        <section aria-label="正在直播" className="min-w-0 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="flex items-center gap-2 text-base font-semibold">
              正在直播
              {live.length > 0 && (
                <span className="text-xs font-normal tabular-nums text-muted">{live.length}</span>
              )}
            </h2>
            <AllLiveLink />
          </div>
          {monitors.isError && (
            <ReadFailure
              name="直播监控"
              stale={monitors.isRefetchError}
              message={monitors.data ? "刷新失败，以下为上次监控结果" : "暂时无法读取直播监控"}
              retry={() => void monitors.refetch()}
              retrying={monitors.isFetching}
            />
          )}
          {monitors.isPending && <RowSkeletons label="正在读取直播监控" rows={2} />}
          {live.length > 0 && (
            <div className="app-scrollbar flex snap-x gap-3 overflow-x-auto pb-2">
              {live.map((monitor) => (
                <LiveCard
                  key={monitor.account_id}
                  monitor={monitor}
                  session={active.get(sourceKey(monitor))}
                />
              ))}
            </div>
          )}
        </section>
      )}

      <section aria-label="时间流" className="min-w-0 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-base font-semibold">时间流</h2>
          <AllLiveLink />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-muted">直播</span>
          {(["all", "bilibili", "douyin"] as const).map((value) => (
            <Button
              key={value}
              size="compact"
              variant="ghost"
              aria-pressed={site === value}
              onClick={() => setSite(value)}
              className="aria-pressed:bg-accent-soft aria-pressed:text-accent"
            >
              {value === "all" ? "全部平台" : platform[value]}
            </Button>
          ))}
          {query && <span className="ml-auto text-xs text-muted">已加载直播记录</span>}
        </div>
        {sessions.isError && !sessions.isFetchNextPageError && (
          <ReadFailure
            name="直播记录"
            stale={!!sessions.data}
            retry={() => void sessions.refetch()}
            retrying={sessions.isFetching}
          />
        )}
        {sessions.isPending ? (
          <RowSkeletons label="正在读取直播记录" rows={4} />
        ) : (
          sessions.data &&
          groups.size === 0 && (
            <div className="surface-panel grid justify-items-center gap-2 p-8 text-center text-sm text-secondary">
              <Radio className="size-6 text-muted" aria-hidden />
              {query || site !== "all"
                ? "已加载记录中没有匹配的直播"
                : rows.length
                  ? "暂无其他直播记录"
                  : "暂无直播记录"}
              {!query && site === "all" && !rows.length && (
                <Link to="/creators" className="text-xs text-accent hover:underline">
                  管理关注的博主
                </Link>
              )}
            </div>
          )
        )}
        {[...groups].map(([date, items]) => (
          <div key={date} className="space-y-2">
            <h3 className="text-xs font-medium tabular-nums text-muted">{date}</h3>
            <ul className="surface-panel divide-y divide-border overflow-hidden">
              {items.map((row) => (
                <li key={row.id}>
                  <Link
                    to={"/live/" + row.id}
                    className="group flex items-center gap-3 px-3 py-3 hover:bg-surface-muted @sm:px-4"
                  >
                    <time
                      dateTime={row.detected_at}
                      title={formatBeijingTime(row.detected_at)}
                      className="shrink-0 text-xs tabular-nums text-muted"
                    >
                      {formatBeijingTime(row.detected_at).slice(11, 16)}
                    </time>
                    <SessionAvatar session={row} name={nameFor(row)} />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1">
                        <span className="truncate text-sm font-semibold group-hover:text-accent">
                          {nameFor(row)}
                        </span>
                        <span className="inline-flex shrink-0 [&_svg]:size-4 [&_svg]:rounded-[4px]">
                          <PlatformBadge kind={row.platform} />
                        </span>
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted">
                        <span>直播记录</span>
                        {row.recorded_ms > 0 && (
                          <span className="tabular-nums">已录 {offset(row.recorded_ms)}</span>
                        )}
                      </div>
                    </div>
                    <DetailBadge session={row} />
                    <ChevronRight
                      className="hidden size-4 shrink-0 text-muted @sm:block"
                      aria-hidden
                    />
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        ))}
        {sessions.isFetchNextPageError && (
          <ReadFailure
            name="更多直播记录"
            retry={() => void sessions.fetchNextPage()}
            retrying={sessions.isFetchingNextPage}
          />
        )}
        {hasNextPage && !sessions.isFetchNextPageError && (
          <div ref={sentinel} className="flex justify-center">
            <Button
              variant="ghost"
              size="compact"
              disabled={isFetching}
              onClick={() => void fetchNextPage({ cancelRefetch: false })}
            >
              {" "}
              {sessions.isFetchingNextPage ? "正在加载…" : "加载更多直播记录"}
            </Button>
          </div>
        )}
      </section>
    </div>
  );
}
