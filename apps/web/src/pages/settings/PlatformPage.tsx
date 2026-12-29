import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ScanLine } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { Credential, CredentialPlatform } from "../../api/credentials";
import { getPlatformHistory } from "../../api/system";
import { Pagination } from "../../components/Pagination";
import { PanelHeading } from "../../components/PanelHeader";
import { PlatformLogo } from "../../components/PlatformLogo";
import { usePlatformAuthPanel } from "../../components/platformAuthContext";
import { ReadFailure } from "../../components/ReadFailure";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { ContentTab, ContentTabs } from "../../components/ui/content-tabs";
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
  const tabs = ["影响范围", "请求与限制", "扫码历史"] as const;
  const [tab, setTab] = useState<(typeof tabs)[number]>("影响范围");
  const monitors = useLiveMonitors();
  const accounts =
    monitors.isSuccess && !monitors.isPaused
      ? monitors.data.filter((m) => m.platform === platform)
      : [];
  const page = usePagination(accounts, "settings.platform.accounts", platform, 5);
  return (
    <div className="min-w-0 space-y-3 px-4 pb-4 text-sm">
      <ContentTabs aria-label={platformNames[platform] + "授权详情"}>
        {tabs.map((item) => (
          <ContentTab
            key={item}
            className="pointer-coarse:min-h-11"
            active={tab === item}
            onClick={() => setTab(item)}
          >
            {item}
          </ContentTab>
        ))}
      </ContentTabs>
      {tab === "影响范围" &&
        (monitors.isError || monitors.isPaused ? (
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
        ))}
      {tab === "请求与限制" && (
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
      {tab === "扫码历史" && <ScanHistory platform={platform} />}
    </div>
  );
}

export function PlatformPage() {
  const [params, setParams] = useSearchParams();
  const { setPanel } = usePlatformAuthPanel();
  const { health, ready, fake } = useServiceHealth();
  const { query, credentials } = usePlatformStatus(fake, ready);
  const open = params.get("platform");
  return (
    <section className="surface-panel divide-y divide-border">
      <div className="flex flex-wrap items-center gap-2 px-4 py-3">
        <PanelHeading icon={ScanLine}>平台授权</PanelHeading>
        {fake && <StatusBadge tone="warning">模拟环境</StatusBadge>}
      </div>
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
          return (
            <section key={platform} aria-label={platformNames[platform] + "访问身份"}>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-4">
                <PlatformLogo platform={platform} />
                <div className="min-w-0 flex-1 basis-36">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-medium">{platformNames[platform]}</h3>
                    <StatusBadge tone={valid ? "success" : "warning"}>
                      {item ? credentialLabel(item) : "状态未知"}
                    </StatusBadge>
                  </div>
                  <p className="mt-1 text-xs leading-5 wrap-anywhere text-secondary">
                    {item && valid ? accountLabel(item, fake) + " · " : ""}
                    {item?.checked_at
                      ? "核验于 " + formatBeijingTime(item.checked_at)
                      : "暂无核验时间"}
                  </p>
                  {item?.check_reason && !valid && (
                    <p className="text-xs text-warning">
                      {checkReasons[item.check_reason]}
                      {item.next_check_at &&
                        " · " + formatBeijingTime(item.next_check_at) + " 后复核"}
                    </p>
                  )}
                </div>
                <div className="ml-auto flex items-center gap-2">
                  <Button
                    variant="ghost"
                    size="compact"
                    aria-expanded={expanded}
                    aria-controls={"platform-" + platform}
                    aria-label={platformNames[platform] + "授权详情"}
                    onClick={() => setParams(expanded ? {} : { platform }, { replace: true })}
                  >
                    详情
                    <ChevronDown aria-hidden className={expanded ? "rotate-180" : ""} />
                  </Button>
                  <Button
                    size="compact"
                    variant={item?.requires_scan ? "primary" : "secondary"}
                    onClick={() => setPanel(platform)}
                  >
                    {item?.requires_scan ? "扫码授权" : "管理授权"}
                  </Button>
                </div>
              </div>
              <div id={"platform-" + platform} hidden={!expanded}>
                {expanded && <PlatformDetails platform={platform} credential={item} />}
              </div>
            </section>
          );
        })
      )}
    </section>
  );
}
