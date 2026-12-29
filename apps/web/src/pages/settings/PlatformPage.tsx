import { useQuery } from "@tanstack/react-query";
import { ChevronDown } from "lucide-react";
import { useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import type { Credential, CredentialPlatform } from "../../api/credentials";
import { getPlatformHistory } from "../../api/system";
import { Pagination } from "../../components/Pagination";
import { SectionTitle, StateText, SettingRow, Disclosure } from "./SettingsUi";
import { PlatformLogo } from "../../components/PlatformLogo";
import { usePlatformAuthPanel } from "../../components/platformAuthContext";
import { ReadFailure } from "../../components/ReadFailure";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";

import {
  accountLabel,
  checkReasons,
  credentialLabel,
  platformNames,
  platformOrder,
} from "../../lib/platformAuthorization";
import { usePagination } from "../../lib/usePagination";
import { formatBeijingTime } from "../../lib/utils";
import { MonitorStatus } from "../LiveMonitors";
import { useLiveMonitors } from "../useLiveMonitors";
import { SessionLookup } from "./SessionLookup";
import { usePlatformStatus, useServiceHealth } from "./systemQueries";

const historyLabels = {
  pending: "等待扫码",
  scanned: "已扫码",
  confirmed: "已确认",
  cancelled: "已取消",
  expired: "已过期",
  failed: "失败",
  unknown: "结果未知",
};

function ScanHistory({ platform }: { platform: CredentialPlatform }) {
  const history = useQuery({
    queryKey: ["system", "platform-history", platform],
    queryFn: ({ signal }) => getPlatformHistory(platform, signal),
    retry: false,
  });
  if (history.isError || history.isPaused)
    return (
      <ReadFailure
        name="扫码历史"
        retry={() => void history.refetch()}
        retrying={history.isFetching}
      />
    );
  if (!history.data) return <p role="status">正在读取扫码记录…</p>;
  if (!history.data.length) return <p>本机暂无该平台的扫码记录。</p>;
  return (
    <div className="divide-y divide-border">
      <p className="pb-2 text-xs text-secondary">按扫码发起时间显示最近 10 条。</p>
      {history.data.map((row, i) => (
        <p key={row.created_at + String(i)} className="flex flex-wrap justify-between gap-2 py-2">
          <span>{historyLabels[row.state]}</span>
          <time className="text-secondary tabular-nums">
            {formatBeijingTime(row.created_at, "exact")}
          </time>
        </p>
      ))}
    </div>
  );
}

function PlatformDetails({
  platform,
  credential,
}: {
  platform: CredentialPlatform;
  credential: Credential | undefined;
}) {
  const [history, setHistory] = useState(false);
  const [requests, setRequests] = useState(false);
  const { fake } = useServiceHealth();
  const { setPanel } = usePlatformAuthPanel();
  const monitors = useLiveMonitors();
  const accounts =
    monitors.isSuccess && !monitors.isPaused
      ? monitors.data.filter((m) => m.platform === platform)
      : [];
  const page = usePagination(accounts, "settings.platform.accounts", platform, 5);
  return (
    <div className="min-w-0 space-y-3 px-4 pb-4 text-sm">
      <div className="flex flex-wrap items-center gap-2 rounded-lg bg-surface-muted px-3 py-2">
        <div className="min-w-0 flex-1 basis-40 text-xs leading-5 text-secondary">
          {credential && accountLabel(credential, fake)}
          {credential?.checked_at && " · 核验于 " + formatBeijingTime(credential.checked_at)}
        </div>
        <Button size="compact" onClick={() => setPanel(platform)}>
          {credential?.requires_scan
            ? "扫码授权"
            : credential?.check_reason === "VERIFY"
              ? "去验证"
              : "管理授权"}
        </Button>
      </div>
      {monitors.isError || monitors.isPaused ? (
        <ReadFailure
          name="直播监控"
          retry={() => void monitors.refetch()}
          retrying={monitors.isFetching}
        />
      ) : monitors.isPending ? (
        <p role="status">正在核对直播监控…</p>
      ) : !accounts.length ? (
        <p className="text-secondary">该平台暂无启用的直播监控。</p>
      ) : (
        <div>
          <p className="pb-2 text-xs text-secondary">
            使用该平台身份的直播监控 · {accounts.length} 个账号
          </p>
          <div className="divide-y divide-border border-t border-border">
            {page.items.map((m) => (
              <div key={m.account_id} className="flex flex-wrap items-center gap-2 py-3">
                <div className="min-w-0 flex-1 basis-48 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="wrap-anywhere">{m.platform_nickname || m.name}</span>
                    <MonitorStatus monitor={m} />
                  </div>
                  <p className="text-xs text-secondary">
                    {m.last_success_at
                      ? "上次成功 " + formatBeijingTime(m.last_success_at)
                      : "尚无成功记录"}
                    {m.next_poll_at &&
                      " · " +
                        (m.reason === "LIMITED" ? "冷却后重试 " : "下次检测 ") +
                        formatBeijingTime(m.next_poll_at)}
                  </p>
                </div>
                <Button asChild size="compact">
                  <Link to={"/live?monitor=" + m.account_id}>查看监控</Link>
                </Button>
              </div>
            ))}
          </div>
          {accounts.length > 5 && <Pagination {...page.controls} />}
        </div>
      )}
      <Disclosure title="请求与限制" open={requests} onToggle={setRequests}>
        {requests && (
          <>
            <p className="text-xs leading-5 text-secondary">
              {credential?.check_reason && checkReasons[credential.check_reason] + "。"}
              {credential?.next_check_at &&
                "下次身份复核 " + formatBeijingTime(credential.next_check_at) + "。"}
              这里只能查看已保存的直播轮询记录。其他请求没有完整日志。
            </p>
            <SessionLookup platform={platform} />
          </>
        )}
      </Disclosure>
      <Disclosure title="扫码历史" open={history} onToggle={setHistory}>
        {history && <ScanHistory platform={platform} />}
      </Disclosure>
    </div>
  );
}

export function PlatformPage() {
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const navigationState: unknown = location.state;
  const { setPanel } = usePlatformAuthPanel();
  const { health, ready, fake } = useServiceHealth();
  const { query, credentials } = usePlatformStatus(fake, ready);
  const open = params.get("platform");
  const monitors = useLiveMonitors(ready);
  return (
    <div className="space-y-5">
      <SectionTitle title="平台授权">
        {fake && <StatusBadge tone="warning">模拟环境</StatusBadge>}
      </SectionTitle>
      <div className="surface-panel divide-y divide-border">
        {!ready || !credentials ? (
          <div className="px-4 py-4">
            {health.isLoading || (ready && query.isLoading) ? (
              <p role="status" className="text-sm">
                读取授权状态…
              </p>
            ) : (
              <ReadFailure
                name="平台授权"
                message={ready ? "授权状态读取失败。" : "本机服务未就绪，授权状态未知。"}
                retry={() => void (ready ? query.refetch() : health.refetch())}
                retrying={ready ? query.isFetching : health.isFetching}
              />
            )}
          </div>
        ) : (
          platformOrder.map((platform) => {
            const item = credentials.find((row) => row.platform === platform);
            const valid = item?.state === "valid";
            const expanded = platform === open;
            const rows =
              monitors.isSuccess && !monitors.isPaused
                ? monitors.data.filter((m) => m.platform === platform)
                : undefined;
            const monitoring = rows
              ? String(rows.length) +
                " 个监控账号" +
                (rows.some((m) => m.state === "LIVE")
                  ? " · " + String(rows.filter((m) => m.state === "LIVE").length) + " 个直播中"
                  : "")
              : "监控范围待核实";
            const verify = !valid && item?.check_reason === "VERIFY";
            const direct = item?.requires_scan || verify;
            const toggle = () =>
              setParams(expanded ? {} : { platform }, { replace: true, state: navigationState });
            return (
              <section key={platform} aria-label={platformNames[platform] + "访问身份"}>
                <SettingRow
                  leading={<PlatformLogo platform={platform} />}
                  title={platformNames[platform]}
                  description={
                    <>
                      {monitoring}
                      {item?.check_reason && !valid && (
                        <p className="text-warning">
                          {checkReasons[item.check_reason]}
                          {item.next_check_at &&
                            " · " + formatBeijingTime(item.next_check_at) + " 再检查"}
                        </p>
                      )}
                    </>
                  }
                  value={
                    <StateText tone={valid ? "success" : "warning"}>
                      {verify ? "需本人验证" : item ? credentialLabel(item) : "状态未知"}
                    </StateText>
                  }
                  action={
                    <div className="flex flex-wrap items-center gap-1">
                      {direct && !expanded && (
                        <Button size="compact" variant="primary" onClick={() => setPanel(platform)}>
                          {verify ? "去验证" : "扫码授权"}
                        </Button>
                      )}
                      <Button
                        variant={direct ? "ghost" : "secondary"}
                        size="compact"
                        aria-expanded={expanded}
                        aria-controls={"platform-" + platform}
                        aria-label={platformNames[platform] + "授权详情"}
                        onClick={toggle}
                      >
                        {expanded ? "收起" : !direct ? "管理" : <ChevronDown aria-hidden />}
                      </Button>
                    </div>
                  }
                />
                <div id={"platform-" + platform} hidden={!expanded}>
                  {expanded && <PlatformDetails platform={platform} credential={item} />}
                </div>
              </section>
            );
          })
        )}
      </div>
    </div>
  );
}
