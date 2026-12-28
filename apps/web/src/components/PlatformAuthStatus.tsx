import { ReadFailure } from "./ReadFailure";
import { PanelHeading } from "./PanelHeader";
import { usePlatformAuthPanel } from "./platformAuthContext";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, QrCode, RefreshCw, ShieldAlert, ShieldCheck } from "lucide-react";
import { Spinner } from "./ui/skeleton";
import { RowSkeletons } from "./Loading";
import { Fragment } from "react";

import {
  isTemporaryAuthReadError,
  listCredentials,
  listFakeCredentials,
  updateFakeCredential,
  type Credential,
  type CredentialPage,
  type CredentialPlatform,
  type CredentialState,
} from "../api/credentials";
import { queryKeys } from "../api/queryKeys";
import { cn, formatBeijingTime } from "../lib/utils";
import { useSession } from "../session/SessionProvider";
import { PlatformLogo } from "./PlatformLogo";
import { AuthorizationActions } from "./AuthorizationActions";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogDescription,
  DialogTitle,
} from "./ui/dialog";

const platformOrder: readonly CredentialPlatform[] = ["bilibili", "douyin"];
const platformNames: Record<CredentialPlatform, string> = {
  bilibili: "B站",
  douyin: "抖音",
};
const checkReasons: Record<NonNullable<Credential["check_reason"]>, string> = {
  UNKNOWN: "尚未取得有效的身份确认结果",
  LIMITED: "平台限频，等待冷却",
  VERIFY: "平台需要本人验证，等待再次检查",
  PERMISSION_DENIED: "平台拒绝身份检查",
  NAV_TIMEOUT: "连接超时",
  SERVER_ERROR: "平台服务暂时异常",
  NETWORK_INTERRUPTED: "网络连接中断",
  NO_RESPONSE: "未取得预期响应",
};
function accountLabel({ state, display_name }: Credential, fakeMode: boolean) {
  switch (state) {
    case "valid":
      return display_name && (fakeMode || /^[^\s*]?\*{3}[^\s*]?$/u.test(display_name))
        ? display_name
        : "已登录，账号信息未获取";
    case "expired":
      return "登录已失效";
    case "missing":
    case "revoked":
      return "尚未登录";
    case "unknown":
    case "unreadable":
      return "登录状态待确认";
  }
}

const stateMeta: Record<
  CredentialState,
  { label: string; dot: string; badge: string; detail: string }
> = {
  valid: {
    label: "已授权",
    dot: "bg-success",
    badge: "border-success/20 bg-success/10 text-secondary",
    detail: "可直接用于平台请求",
  },
  expired: {
    label: "已过期",
    dot: "bg-warning",
    badge: "border-warning/25 bg-warning/10 text-warning",
    detail: "扫码后恢复本地授权",
  },
  missing: {
    label: "未授权",
    dot: "bg-warning",
    badge: "border-warning/25 bg-warning/10 text-warning",
    detail: "需要扫码授权",
  },
  unreadable: {
    label: "凭据不可读",
    dot: "bg-warning",
    badge: "border-warning/25 bg-warning/10 text-warning",
    detail: "需要重新扫码",
  },
  revoked: {
    label: "已撤销",
    dot: "bg-warning",
    badge: "border-warning/25 bg-warning/10 text-warning",
    detail: "重新授权后恢复使用",
  },
  unknown: {
    label: "状态未知",
    dot: "bg-warning",
    badge: "border-warning/25 bg-surface-muted text-warning",
    detail: "保留上次状态，先检查连接",
  },
};

function credentialLabel(credential: Credential) {
  if (credential.state !== "unknown") return stateMeta[credential.state].label;
  if (credential.check_phase === "checking") return "复核中";
  if (credential.check_phase !== "retry_wait") return stateMeta.unknown.label;
  switch (credential.check_reason) {
    case "LIMITED":
      return "已限频";
    case "PERMISSION_DENIED":
      return "权限受限";
    case "VERIFY":
      return "待验证";
    default:
      return "待复核";
  }
}

const previewStates: readonly CredentialState[] = [
  "valid",
  "expired",
  "missing",
  "unreadable",
  "revoked",
  "unknown",
];

function shouldShowScan(state: CredentialState): boolean {
  return ["expired", "missing", "unreadable", "revoked"].includes(state);
}

function credentialSummary({
  serviceReady,
  loading,
  failed,
  credentials,
}: {
  serviceReady: boolean;
  loading: boolean;
  failed: boolean;
  credentials: readonly Credential[];
}): string {
  if (!serviceReady) {
    return "本地服务未就绪，等待检查平台授权";
  }
  if (loading) {
    return "平台授权检查中";
  }
  if (failed) {
    return "平台授权状态读取失败";
  }
  return `平台授权：${platformOrder
    .map((platform) => {
      const credential = credentials.find((item) => item.platform === platform);
      return `${platformNames[platform]}${credential === undefined ? "状态未知" : credentialLabel(credential)}`;
    })
    .join("，")}`;
}

function finderModule(row: number, column: number, top: number, left: number): boolean | null {
  const localRow = row - top;
  const localColumn = column - left;
  if (localRow < 0 || localRow > 6 || localColumn < 0 || localColumn > 6) {
    return null;
  }
  return (
    localRow === 0 ||
    localRow === 6 ||
    localColumn === 0 ||
    localColumn === 6 ||
    (localRow >= 2 && localRow <= 4 && localColumn >= 2 && localColumn <= 4)
  );
}

function fakeQrModules(platform: CredentialPlatform): Array<{ row: number; column: number }> {
  const seed = platform === "bilibili" ? 11 : 29;
  const modules: Array<{ row: number; column: number }> = [];
  for (let row = 0; row < 21; row += 1) {
    for (let column = 0; column < 21; column += 1) {
      let isFinderArea = false;
      let dark = false;
      for (const [top, left] of [
        [0, 0],
        [0, 14],
        [14, 0],
      ] as const) {
        const finder = finderModule(row, column, top, left);
        if (finder !== null) {
          isFinderArea = true;
          dark = finder;
        }
      }
      if (!isFinderArea) {
        dark = (row * 37 + column * 17 + seed * 29 + row * column * 3) % 11 < 4;
      }
      if (dark) {
        modules.push({ row, column });
      }
    }
  }
  return modules;
}

function FakeQrPreview({ platform }: { platform: CredentialPlatform }) {
  const modules = fakeQrModules(platform);
  return (
    <svg
      viewBox="-1 -1 23 23"
      className="size-28 rounded-[4px] bg-white"
      role="img"
      aria-label={`${platformNames[platform]} Fake 预览二维码，不可真实扫描`}
    >
      <rect x="-1" y="-1" width="23" height="23" fill="#ffffff" />
      {modules.map(({ row, column }) => (
        <rect key={`${row}-${column}`} x={column} y={row} width="1" height="1" fill="#18181b" />
      ))}
    </svg>
  );
}

export function PlatformAuthStatus({
  serviceReady,
  fakeMode,
}: {
  serviceReady: boolean;
  fakeMode: boolean;
}) {
  const queryClient = useQueryClient();
  const { csrfToken } = useSession();
  const { panel, setPanel } = usePlatformAuthPanel();
  const open = panel !== null;
  const orderedPlatforms = panel === "douyin" ? [...platformOrder].reverse() : platformOrder;
  const credentialsQuery = useQuery({
    queryKey: fakeMode ? queryKeys.credentials : [...queryKeys.credentials, "platform"],
    queryFn: ({ signal }) => (fakeMode ? listFakeCredentials(signal) : listCredentials(signal)),
    // Local service health is the gate: never request platform authorization metadata before it is ready.
    enabled: serviceReady,
    staleTime: 15_000,
    // 常驻页面也要感知后台检测到的失效。这里只读本地状态，不向平台发起复验。
    refetchInterval: fakeMode ? false : 15_000,
  });
  const mutation = useMutation({
    mutationFn: ({
      platform,
      state,
    }: {
      platform: CredentialPlatform;
      state: CredentialState;
      source: "scan" | "select" | "check";
    }) => updateFakeCredential(platform, state, csrfToken),
    onSuccess: (updated) => {
      queryClient.setQueryData<CredentialPage>(queryKeys.credentials, (current) =>
        current === undefined
          ? current
          : {
              ...current,
              items: current.items.map((item) =>
                item.platform === updated.platform ? updated : item,
              ),
            },
      );
    },
  });

  const paused = credentialsQuery.fetchStatus === "paused";
  const failed = serviceReady && (credentialsQuery.isError || paused);
  const loading = serviceReady && !failed && credentialsQuery.isPending;
  // 本地状态轮询短暂中断时，保持独立扫码会话挂载。不能用旧授权结果发起新操作。
  const stale =
    failed &&
    !fakeMode &&
    ((paused && !!credentialsQuery.data) ||
      (credentialsQuery.isRefetchError && isTemporaryAuthReadError(credentialsQuery.error)));
  const credentials =
    serviceReady && (!failed || stale) ? (credentialsQuery.data?.items ?? []) : [];
  const checked = serviceReady && !loading && !failed;
  const attentionCount = checked
    ? platformOrder.filter((platform) => credentialFor(platform)?.state !== "valid").length
    : 0;
  const needsAttention = failed || attentionCount > 0;
  const summary = credentialSummary({
    serviceReady,
    loading,
    failed,
    credentials,
  });
  const triggerText = !serviceReady ? "等待服务" : loading ? "检查中" : failed ? "读取失败" : null;

  function credentialFor(platform: CredentialPlatform): Credential | undefined {
    return credentials.find((item) => item.platform === platform);
  }

  return (
    <>
      <button
        type="button"
        className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md px-1.5 text-xs text-secondary transition-colors hover:bg-surface-muted focus-visible:outline-offset-0 aria-expanded:bg-surface-muted md:gap-2"
        title={summary}
        aria-label={fakeMode ? "模拟" + summary : summary}
        aria-haspopup="dialog"
        aria-expanded={open}
        data-testid="platform-auth-trigger"
        onClick={() => setPanel("all")}
      >
        {fakeMode ? <span className="text-warning">模拟</span> : null}
        {!serviceReady || loading ? (
          <Spinner className="text-accent" />
        ) : needsAttention ? (
          <ShieldAlert aria-hidden="true" className="size-4 text-warning md:hidden" />
        ) : (
          <ShieldCheck aria-hidden="true" className="size-4 text-success md:hidden" />
        )}

        {checked ? (
          <span className="hidden items-center gap-3 md:flex">
            {platformOrder.map((platform, index) => {
              const credential = credentialFor(platform);
              return (
                <Fragment key={platform}>
                  {index > 0 ? <span aria-hidden="true" className="h-3.5 w-px bg-border" /> : null}
                  <span className="inline-flex items-center gap-1.5">
                    <PlatformLogo platform={platform} compact />
                    <span className="font-medium text-ink">{platformNames[platform]}</span>
                    <span
                      className={cn(
                        "rounded px-1.5 py-0.5 text-[11px] font-medium",
                        credential?.state === "valid"
                          ? "bg-success/10 text-success"
                          : "bg-warning/10 text-warning",
                      )}
                    >
                      {credential ? credentialLabel(credential) : stateMeta.unknown.label}
                    </span>
                  </span>
                </Fragment>
              );
            })}
          </span>
        ) : (
          <span className="hidden md:inline">{triggerText}</span>
        )}

        <ChevronUp aria-hidden className="hidden size-3.5 text-muted md:block" />
        <span className="flex items-center md:hidden" aria-hidden="true">
          {attentionCount > 0 ? (
            <span className="grid size-5 place-items-center rounded-full bg-warning/15 text-[10px] font-semibold text-warning tabular">
              {attentionCount}
            </span>
          ) : checked ? (
            <span className="size-1.5 rounded-full bg-success" />
          ) : null}
        </span>
      </button>

      <Dialog
        open={open}
        onOpenChange={(next) => {
          if (!next) {
            setPanel(null);
            if (!fakeMode && serviceReady && panel && panel !== "all") {
              void credentialsQuery.refetch({ cancelRefetch: false });
              void queryClient.invalidateQueries({ queryKey: queryKeys.liveMonitors });
            }
          }
        }}
      >
        <DialogContent motion="right-sheet" className="p-0">
          <div className="flex h-full min-h-0 flex-col">
            <DialogHeader className="py-5">
              <div className="flex flex-wrap items-center gap-2">
                <DialogTitle icon={ShieldCheck}>平台授权</DialogTitle>
                {fakeMode ? (
                  <Badge className="border-warning/30 bg-warning/10 text-warning">Fake 预览</Badge>
                ) : null}
              </div>
              <DialogDescription>
                仅在本地服务正常后读取 B站与抖音的授权状态；Cookie、密文和真实凭证不会在此展示。
              </DialogDescription>
            </DialogHeader>

            <DialogBody className="space-y-0 p-5">
              {!serviceReady ? (
                <div role="status" className="flex items-start gap-2 py-2 text-xs text-secondary">
                  <Spinner className="mt-0.5 text-accent" />
                  <div>
                    <p className="font-medium text-ink">等待本地服务连接</p>
                    <p className="mt-1 text-xs">连接恢复后自动读取授权状态。</p>
                  </div>
                </div>
              ) : null}

              {fakeMode ? (
                <div className="mb-4 flex items-start gap-2.5 rounded-[8px] border border-warning/20 bg-warning/5 p-3 text-xs">
                  <ShieldAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warning" />
                  <p className="text-secondary">
                    <span className="font-medium text-warning">Fake 预览：</span>
                    状态与二维码仅用于本地界面演示，不会连接真实平台。
                  </p>
                </div>
              ) : null}

              {serviceReady && loading ? (
                <RowSkeletons rows={2} label="本地服务已连接，正在读取平台授权状态" />
              ) : null}

              {failed ? (
                <ReadFailure
                  name="平台授权状态"
                  message="平台授权状态读取失败。"
                  stale={stale}
                  retrying={credentialsQuery.isFetching}
                  retry={() => void credentialsQuery.refetch()}
                />
              ) : null}

              {mutation.isError ? (
                <div
                  role="alert"
                  className="mb-4 rounded-[8px] border border-danger/30 bg-danger/5 px-3 py-2 text-sm text-danger"
                >
                  Fake 授权状态更新失败，请重试。
                </div>
              ) : null}

              <div className="space-y-4">
                {checked || stale
                  ? orderedPlatforms.map((platform) => {
                      const credential = credentialFor(platform);
                      if (credential === undefined) {
                        return (
                          <p key={platform} className="text-sm text-warning">
                            {platformNames[platform]}授权状态未知，请稍后再查看。
                          </p>
                        );
                      }
                      const meta = stateMeta[stale ? "unknown" : credential.state];
                      const platformName = platformNames[platform];
                      const showQr = shouldShowScan(credential.state);
                      const platformBusy =
                        mutation.isPending && mutation.variables.platform === platform;
                      return (
                        <article
                          key={platform}
                          data-testid={`platform-credential-${platform}`}
                          className="rounded-[8px] border border-border bg-surface p-4"
                        >
                          <div className="flex items-start justify-between gap-3">
                            <div className="flex min-w-0 items-center gap-3">
                              <PlatformLogo platform={platform} />
                              <div className="min-w-0">
                                <h3 className="font-semibold text-ink">{platformName}</h3>
                                <p className="break-words text-xs text-muted">
                                  {stale ? "等待刷新授权状态" : accountLabel(credential, fakeMode)}
                                </p>
                              </div>
                            </div>
                            <span
                              className={cn(
                                "inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-1 text-xs",
                                meta.badge,
                              )}
                            >
                              <span
                                aria-hidden="true"
                                className={cn("size-1.5 rounded-full", meta.dot)}
                              />
                              {stale ? "待更新" : credentialLabel(credential)}
                            </span>
                          </div>

                          {stale ? null : credential.check_phase === "checking" ? (
                            <div
                              role="status"
                              className="mt-4 rounded-[6px] border border-border bg-surface-muted/60 px-3 py-2 text-xs text-secondary"
                            >
                              正在检查连接并核验登录状态
                            </div>
                          ) : credential.state === "valid" ? (
                            <div className="mt-4 rounded-[6px] border border-success/15 bg-success/5 px-3 py-2 text-xs text-secondary">
                              已连接，正在复用本地授权
                            </div>
                          ) : null}

                          {!stale && (
                            <dl className="mt-4 grid grid-cols-[88px_minmax(0,1fr)] gap-x-3 gap-y-2 text-xs">
                              <dt className="text-muted">最近检查</dt>
                              <dd className="text-right text-secondary">
                                {credential.checked_at === null
                                  ? "尚未检查"
                                  : formatBeijingTime(credential.checked_at)}
                              </dd>
                              {credential.check_phase === "retry_wait" &&
                              credential.next_check_at ? (
                                <>
                                  <dt className="text-muted">检查结果</dt>
                                  <dd className="text-right text-secondary">
                                    {credential.check_reason
                                      ? checkReasons[credential.check_reason]
                                      : "待确认"}
                                  </dd>
                                  <dt className="text-muted">下次检查</dt>
                                  <dd className="text-right text-secondary">
                                    {formatBeijingTime(credential.next_check_at)}
                                  </dd>
                                </>
                              ) : null}
                              <dt className="text-muted">本地复用</dt>
                              <dd className="text-right text-secondary">
                                {credential.reusable ? "可复用本地授权" : "不可复用"}
                              </dd>
                              <dt className="text-muted">后续动作</dt>
                              <dd className="text-right text-secondary">{meta.detail}</dd>
                              {credential.error_code !== null ? (
                                <>
                                  <dt className="text-muted">安全错误码</dt>
                                  <dd className="text-right font-mono text-[11px] text-secondary">
                                    {credential.error_code}
                                  </dd>
                                </>
                              ) : null}
                            </dl>
                          )}

                          {!fakeMode && open ? (
                            <AuthorizationActions credential={credential} stale={stale} />
                          ) : null}
                          {fakeMode && showQr ? (
                            <div className="mt-4 rounded-[8px] border border-border bg-surface-muted/60 p-4 text-center">
                              <div className="inline-flex rounded-[6px] border border-border bg-white p-2 shadow-sm">
                                <FakeQrPreview platform={platform} />
                              </div>
                              <div className="mt-3 text-sm font-medium text-ink">
                                {platformName} 扫码授权
                              </div>
                              <p className="mx-auto mt-1 max-w-[300px] text-xs leading-5 text-secondary">
                                当前为 Fake
                                预览二维码，不可真实扫描。正式版会在此显示平台授权二维码并自动刷新状态。
                              </p>
                              <Button
                                type="button"
                                variant="primary"
                                size="compact"
                                className="mt-3"
                                aria-label={`模拟 ${platformName} 扫码成功`}
                                disabled={mutation.isPending}
                                loading={platformBusy && mutation.variables.source === "scan"}
                                loadingLabel="确认中"
                                onClick={() =>
                                  mutation.mutate({ platform, state: "valid", source: "scan" })
                                }
                              >
                                <QrCode aria-hidden="true" />
                                模拟扫码成功
                              </Button>
                            </div>
                          ) : null}

                          {!stale && credential.state === "unknown" ? (
                            <div className="mt-4 rounded-[6px] border border-warning/20 bg-warning/5 px-3 py-2 text-xs leading-5 text-secondary">
                              已保留上次已知凭证，系统会自动复核连接。核验有效后自动恢复因登录异常暂停的直播监控。
                            </div>
                          ) : null}
                        </article>
                      );
                    })
                  : null}
              </div>

              {checked && fakeMode && credentials.length > 0 ? (
                <section
                  aria-label="Fake 授权状态控制"
                  className="mt-5 rounded-[8px] border border-border bg-surface-muted/60 p-4"
                >
                  <div className="flex items-center justify-between gap-2">
                    <PanelHeading as="h3" icon={ShieldCheck} className="text-xs text-secondary">
                      Fake 状态预览
                    </PanelHeading>
                    <Badge>仅本地</Badge>
                  </div>
                  <div className="mt-3 space-y-2">
                    {platformOrder.map((platform) => {
                      const credential = credentialFor(platform);
                      if (credential === undefined) {
                        return null;
                      }
                      const platformName = platformNames[platform];
                      const platformBusy =
                        mutation.isPending && mutation.variables.platform === platform;
                      return (
                        <div
                          key={platform}
                          className="grid grid-cols-[44px_minmax(0,1fr)_32px] items-center gap-2"
                        >
                          <span className="text-xs text-secondary">{platformName}</span>
                          <div className="relative">
                            <select
                              aria-label={`模拟 ${platformName} 授权状态`}
                              className="h-8 w-full appearance-none rounded-[6px] border border-border bg-surface py-0 pr-8 pl-2.5 text-xs text-ink disabled:opacity-50"
                              value={credential.state}
                              aria-busy={platformBusy && mutation.variables.source === "select"}
                              disabled={mutation.isPending}
                              onChange={(event) =>
                                mutation.mutate({
                                  platform,
                                  state: event.target.value as CredentialState,
                                  source: "select",
                                })
                              }
                            >
                              {previewStates.map((state) => (
                                <option key={state} value={state}>
                                  {stateMeta[state].label}
                                </option>
                              ))}
                            </select>
                            {platformBusy && mutation.variables.source === "select" ? (
                              <Spinner className="pointer-events-none absolute top-1/2 right-2.5 size-3.5 -translate-y-1/2 text-accent" />
                            ) : (
                              <ChevronDown
                                aria-hidden="true"
                                className="pointer-events-none absolute top-1/2 right-2.5 size-3.5 -translate-y-1/2 text-muted"
                              />
                            )}
                          </div>
                          <Button
                            type="button"
                            variant="ghost"
                            size="iconCompact"
                            aria-label={`模拟检查 ${platformName}`}
                            disabled={mutation.isPending}
                            loading={platformBusy && mutation.variables.source === "check"}
                            onClick={() =>
                              mutation.mutate({
                                platform,
                                state: credential.state,
                                source: "check",
                              })
                            }
                          >
                            <RefreshCw aria-hidden />
                          </Button>
                        </div>
                      );
                    })}
                  </div>
                  <p className="mt-3 text-[11px] leading-5 text-muted">
                    用于切换已授权、过期、未授权、不可读、撤销和未知状态，不会生成真实二维码或访问平台。
                  </p>
                </section>
              ) : null}
            </DialogBody>
            <DialogFooter className="justify-start">
              <p className="text-xs leading-5 text-muted">
                这里显示用于访问平台的登录账号。博主的公开主页可在博主管理中绑定。
              </p>
            </DialogFooter>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
