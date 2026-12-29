import { useQuery } from "@tanstack/react-query";
import { ChevronDown, LogOut, RefreshCw, ShieldCheck } from "lucide-react";
import { getSystemAccess } from "../../api/system";
import { PanelHeading } from "../../components/PanelHeader";
import { ReadFailure } from "../../components/ReadFailure";
import { Button } from "../../components/ui/button";
import { formatBeijingTime } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";
import { RecentChanges } from "./SystemEvidence";
import { useOverview } from "./systemQueries";

export function SecurityPage() {
  const { session, logout, logoutPending, errorMessage } = useSession();
  const query = useQuery({
    queryKey: ["system", "access"],
    queryFn: ({ signal }) => getSystemAccess(signal),
    retry: false,
    gcTime: 0,
  });
  const access = query.isSuccess && !query.isPaused ? query.data : undefined;
  const overview = useOverview();
  const refresh = () => {
    void query.refetch();
    void overview.refetch();
  };
  return (
    <div className="space-y-4 text-sm">
      <section className="surface-panel divide-y divide-border">
        <div className="flex flex-wrap items-center gap-2 px-4 py-3">
          <PanelHeading icon={ShieldCheck}>当前登录</PanelHeading>
          <Button
            className="ml-auto"
            size="compact"
            loading={query.isFetching}
            disabled={query.isFetching}
            onClick={refresh}
          >
            <RefreshCw aria-hidden />
            刷新
          </Button>
        </div>
        {access ? (
          <div className="space-y-3 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium">
                {access.password_authenticated ? "密码登录" : "本机会话"}
              </span>
              <span className="text-secondary tabular-nums">
                登录于 {formatBeijingTime(access.created_at)}
              </span>
            </div>
            <p className="text-xs leading-5 text-secondary">
              若没有新活动，当前会话将在 {formatBeijingTime(access.idle_expires_at)}{" "}
              过期。最长有效至 {formatBeijingTime(access.absolute_expires_at)}。
            </p>
          </div>
        ) : (
          <div className="p-4">
            {query.isLoading ? (
              <span role="status">读取会话信息…</span>
            ) : (
              <ReadFailure name="登录与访问范围" retry={refresh} retrying={query.isFetching} />
            )}
          </div>
        )}
        {session?.authenticated && (
          <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
            <p className="text-xs text-secondary">退出当前会话会保留抖音和 B 站授权。</p>
            <Button
              variant="secondary"
              size="compact"
              disabled={logoutPending}
              loading={logoutPending}
              onClick={() => void logout().catch(() => undefined)}
            >
              <LogOut aria-hidden />
              退出当前会话
            </Button>
            {errorMessage && (
              <p role="alert" className="text-danger">
                {errorMessage}
              </p>
            )}
          </div>
        )}
      </section>
      {access && (
        <section className="surface-panel divide-y divide-border">
          <details className="group px-4">
            <summary className="flex min-h-11 cursor-pointer items-center gap-2 py-3 font-medium">
              其他有效会话
              <span className="ml-auto text-secondary tabular-nums">{access.other_sessions}</span>
              <ChevronDown className="size-4 text-muted group-open:rotate-180" aria-hidden />
            </summary>
            <div className="space-y-2 pb-4 text-xs text-secondary">
              <p>同一设备可能有多个会话。这里只显示最近 10 个会话的活动时间。</p>
              {access.recent_activity.map((time, i) => (
                <p key={time + String(i)} className="flex flex-wrap justify-between gap-2">
                  <span>上次活动</span>
                  <time>{formatBeijingTime(time, "exact")}</time>
                </p>
              ))}
            </div>
          </details>
          <div className="space-y-3 p-4">
            <h3 className="font-medium">网络与访问</h3>
            <dl className="space-y-2 text-secondary">
              {(
                [
                  ["登录密码", access.password_required ? "需要" : "未要求"],
                  ["局域网访问", access.lan_enabled ? "已启用" : "未启用"],
                  ["远程访问", access.remote_enabled ? "已启用" : "未启用"],
                  ["会话 Cookie", access.cookie_secure ? "仅限 HTTPS" : "未限定 HTTPS"],
                ] as const
              ).map(([name, status]) => (
                <div className="flex items-center justify-between gap-2" key={name}>
                  <dt>{name}</dt>
                  <dd>{status}</dd>
                </div>
              ))}
            </dl>
          </div>
        </section>
      )}
      {overview.isSuccess && !overview.isPaused && (
        <RecentChanges changes={overview.data.changes} />
      )}
      {(overview.isError || overview.isPaused) && (
        <ReadFailure
          name="配置变更记录"
          retry={() => void overview.refetch()}
          retrying={overview.isFetching}
        />
      )}
    </div>
  );
}
