import { useQuery } from "@tanstack/react-query";
import { Layers, Monitor, RefreshCw } from "lucide-react";
import { useState, useRef } from "react";
import { getSystemAccess } from "../../api/system";
import { ReadFailure } from "../../components/ReadFailure";
import { Button } from "../../components/ui/button";
import { formatBeijingTime } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";
import { Disclosure, SectionTitle, SettingGroup, SettingRow, StateText } from "./SettingsUi";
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
  const [panel, setPanel] = useState<"logout" | "others" | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const refresh = () => {
    void query.refetch();
    void overview.refetch();
  };
  const cancel = () => {
    setPanel(null);
    trigger.current?.focus();
  };
  return (
    <div className="space-y-5 text-sm">
      <SectionTitle title="安全与设备">
        <Button size="compact" loading={query.isFetching} onClick={refresh}>
          <RefreshCw aria-hidden />
          刷新
        </Button>
      </SectionTitle>
      <SettingGroup title="登录情况">
        <div>
          <SettingRow
            icon={Monitor}
            title="当前登录"
            description={
              access
                ? (access.password_authenticated ? "密码登录" : "本机会话") +
                  " · " +
                  formatBeijingTime(access.created_at)
                : query.isPending
                  ? "读取会话信息…"
                  : "登录详情未核实"
            }
            value={session?.authenticated && <StateText tone="success">使用中</StateText>}
            action={
              session?.authenticated && (
                <Button
                  ref={trigger}
                  variant="danger"
                  size="compact"
                  disabled={logoutPending}
                  aria-expanded={panel === "logout"}
                  onClick={() => setPanel(panel === "logout" ? null : "logout")}
                >
                  退出登录
                </Button>
              )
            }
          />
          {panel === "logout" && (
            <div
              className="mx-3 mb-3 space-y-3 rounded-lg bg-surface-muted p-3"
              onKeyDown={(event) => {
                if (event.key === "Escape" && !logoutPending) cancel();
              }}
            >
              <p>只退出当前会话，保留抖音和 B 站授权，录制继续进行。</p>
              <div className="flex gap-2">
                <Button disabled={logoutPending} onClick={cancel}>
                  取消
                </Button>
                <Button
                  variant="danger"
                  loading={logoutPending}
                  onClick={() => void logout().catch(() => undefined)}
                >
                  确认退出
                </Button>
              </div>
              {errorMessage && (
                <p role="alert" className="text-danger">
                  {errorMessage}
                </p>
              )}
            </div>
          )}
        </div>
        {access ? (
          <div>
            <SettingRow
              icon={Layers}
              title="其他有效登录"
              description={String(access.other_sessions) + " 个会话"}
              action={
                access.other_sessions > 0 && (
                  <Button
                    size="compact"
                    variant="ghost"
                    className="text-accent"
                    aria-expanded={panel === "others"}
                    onClick={() => setPanel(panel === "others" ? null : "others")}
                  >
                    {panel === "others" ? "收起" : "查看"}
                  </Button>
                )
              }
            />
            {panel === "others" && (
              <div className="space-y-2 px-4 pb-4 text-xs text-secondary">
                <p>同一设备可能有多个会话。这里只显示最近 10 个会话的活动时间。</p>
                {access.recent_activity.map((time, i) => (
                  <p key={time + String(i)} className="flex flex-wrap justify-between gap-2">
                    <span>上次活动</span>
                    <time>{formatBeijingTime(time, "exact")}</time>
                  </p>
                ))}
              </div>
            )}
          </div>
        ) : (
          !query.isPending && (
            <div className="p-4">
              <ReadFailure name="登录与访问范围" retry={refresh} retrying={query.isFetching} />
            </div>
          )
        )}
      </SettingGroup>
      {access && (
        <>
          <SettingGroup title="访问保护">
            <SettingRow
              title="允许访问的范围"
              value={[
                "本机",
                ...(access.lan_enabled ? ["局域网"] : []),
                ...(access.remote_enabled ? ["远程"] : []),
              ].join("、")}
            />
            <SettingRow
              title="登录密码"
              value={
                <StateText tone={access.password_required ? "success" : "warning"}>
                  {access.password_required ? "需要密码" : "未要求"}
                </StateText>
              }
            />
          </SettingGroup>
          <div>
            <Disclosure title="会话有效期与访问详情">
              <div className="space-y-2 text-sm text-secondary">
                <p>
                  无新活动时将在 {formatBeijingTime(access.idle_expires_at)} 过期。最长有效至{" "}
                  {formatBeijingTime(access.absolute_expires_at)}。
                </p>
                <p>
                  局域网访问{access.lan_enabled ? "已启用" : "未启用"}，远程访问
                  {access.remote_enabled ? "已启用" : "未启用"}。会话 Cookie{" "}
                  {access.cookie_secure ? "仅限 HTTPS" : "未限定 HTTPS"}。
                </p>
              </div>
            </Disclosure>
            {overview.isSuccess && !overview.isPaused && (
              <RecentChanges changes={overview.data.changes} title="配置与密钥变更记录" />
            )}
            {(overview.isError || overview.isPaused) && (
              <ReadFailure
                name="配置变更记录"
                retry={() => void overview.refetch()}
                retrying={overview.isFetching}
              />
            )}
          </div>
        </>
      )}
    </div>
  );
}
