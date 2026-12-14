import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronDown,
  LoaderCircle,
  QrCode,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { Fragment, useState } from "react";

import {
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
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./ui/dialog";

const platformOrder: readonly CredentialPlatform[] = ["bilibili", "douyin"];
const platformNames: Record<CredentialPlatform, string> = {
  bilibili: "B站",
  douyin: "抖音",
};
const platformMarks: Record<CredentialPlatform, string> = {
  bilibili: "B",
  douyin: "抖",
};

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
  fakeMode,
  loading,
  failed,
  credentials,
}: {
  serviceReady: boolean;
  fakeMode: boolean;
  loading: boolean;
  failed: boolean;
  credentials: readonly Credential[];
}): string {
  if (!serviceReady) {
    return "本地服务未就绪，等待检查平台授权";
  }
  if (!fakeMode) {
    return "平台授权状态未接入";
  }
  if (loading) {
    return "平台授权检查中";
  }
  if (failed) {
    return "平台授权状态不可用";
  }
  return `平台授权：${platformOrder
    .map((platform) => {
      const credential = credentials.find((item) => item.platform === platform);
      return `${platformNames[platform]}${credential === undefined ? "状态未知" : stateMeta[credential.state].label}`;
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
  const [open, setOpen] = useState(false);
  const credentialsQuery = useQuery({
    queryKey: queryKeys.credentials,
    queryFn: ({ signal }) => listFakeCredentials(signal),
    // Local service health is the gate: never request platform authorization metadata before it is ready.
    enabled: serviceReady && fakeMode,
    staleTime: 15_000,
  });
  const mutation = useMutation({
    mutationFn: ({ platform, state }: { platform: CredentialPlatform; state: CredentialState }) =>
      updateFakeCredential(platform, state, csrfToken),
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

  const credentials = serviceReady ? (credentialsQuery.data?.items ?? []) : [];
  const loading = serviceReady && fakeMode && credentialsQuery.isPending;
  const failed = serviceReady && fakeMode && credentialsQuery.isError;
  const needsAttention =
    serviceReady &&
    fakeMode &&
    (failed || credentials.some((credential) => credential.state !== "valid"));
  const attentionCount = credentials.filter((credential) => credential.state !== "valid").length;
  const summary = credentialSummary({
    serviceReady,
    fakeMode,
    loading,
    failed,
    credentials,
  });
  const triggerText = !serviceReady
    ? "等待服务"
    : !fakeMode
      ? "授权未接入"
      : loading
        ? "检查中"
        : failed
          ? "状态未知"
          : null;

  function credentialFor(platform: CredentialPlatform): Credential | undefined {
    return credentials.find((item) => item.platform === platform);
  }

  return (
    <>
      <button
        type="button"
        className={cn(
          "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-[7px] border px-2.5 text-xs transition-[background-color,border-color,color,transform] duration-150 ease-out active:scale-[0.98] focus-visible:outline-offset-0",
          serviceReady && needsAttention
            ? "border-warning/25 bg-warning/5 text-secondary hover:bg-warning/10"
            : "border-border bg-surface-muted/60 text-secondary hover:bg-surface-muted",
        )}
        aria-label={summary}
        aria-haspopup="dialog"
        aria-expanded={open}
        data-testid="platform-auth-trigger"
        onClick={() => setOpen(true)}
      >
        {!serviceReady || loading ? (
          <LoaderCircle aria-hidden="true" className="size-4 animate-spin text-muted" />
        ) : needsAttention ? (
          <ShieldAlert aria-hidden="true" className="size-4 text-warning" />
        ) : (
          <ShieldCheck
            aria-hidden="true"
            className={cn("size-4", fakeMode && !failed ? "text-success" : "text-muted")}
          />
        )}

        {serviceReady && fakeMode && credentials.length > 0 ? (
          <span className="hidden items-center gap-1.5 sm:flex">
            {platformOrder.map((platform, index) => {
              const credential = credentialFor(platform);
              if (credential === undefined) {
                return null;
              }
              const meta = stateMeta[credential.state];
              return (
                <Fragment key={platform}>
                  {index > 0 ? <span aria-hidden="true" className="h-3.5 w-px bg-border" /> : null}
                  <span className="inline-flex items-center gap-1.5">
                    <span aria-hidden="true" className={cn("size-1.5 rounded-full", meta.dot)} />
                    <span>{platformNames[platform]}</span>
                    <span
                      className={cn(
                        "hidden text-[11px] md:inline",
                        credential.state === "valid" ? "text-muted" : "font-medium text-warning",
                      )}
                    >
                      {meta.label}
                    </span>
                  </span>
                </Fragment>
              );
            })}
          </span>
        ) : (
          <span className="hidden sm:inline">{triggerText}</span>
        )}

        <span className="flex items-center sm:hidden" aria-hidden="true">
          {needsAttention && attentionCount > 0 ? (
            <span className="grid size-5 place-items-center rounded-full bg-warning/15 text-[10px] font-semibold text-warning tabular">
              {attentionCount}
            </span>
          ) : serviceReady && fakeMode && !loading ? (
            <span className="size-1.5 rounded-full bg-success" />
          ) : null}
        </span>
      </button>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent motion="right-sheet" className="p-0">
          <div className="flex h-full min-h-0 flex-col">
            <div className="border-b border-border px-5 py-5 pr-12">
              <div className="flex flex-wrap items-center gap-2">
                <ShieldCheck aria-hidden="true" className="size-5 text-accent" />
                <DialogTitle>平台授权</DialogTitle>
                {fakeMode ? (
                  <Badge className="border-warning/30 bg-warning/10 text-warning">Fake 预览</Badge>
                ) : null}
              </div>
              <DialogDescription>
                仅在本地服务正常后读取 B站与抖音的授权状态；Cookie、密文和真实凭证不会在此展示。
              </DialogDescription>
            </div>

            <div className="app-scrollbar min-h-0 flex-1 overflow-y-auto p-5">
              {!serviceReady ? (
                <div
                  role="status"
                  className="flex items-start gap-3 rounded-[8px] border border-border bg-surface-muted p-4 text-sm text-secondary"
                >
                  <LoaderCircle
                    aria-hidden="true"
                    className="mt-0.5 size-4 shrink-0 animate-spin"
                  />
                  <div>
                    <p className="font-medium text-ink">等待本地服务连接</p>
                    <p className="mt-1 text-xs">
                      本地服务恢复健康后才会请求平台授权状态，当前不显示上次缓存作为实时结果。
                    </p>
                  </div>
                </div>
              ) : null}

              {serviceReady && !fakeMode ? (
                <div className="rounded-[8px] border border-border bg-surface-muted p-4 text-sm text-secondary">
                  正式平台授权状态属于 M1-01，目前尚未接入。Fake 环境会显示明确标记的本地预览。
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
                <div role="status" className="py-12 text-center text-sm text-secondary">
                  本地服务已连接，正在读取平台授权状态…
                </div>
              ) : null}

              {failed ? (
                <div
                  role="alert"
                  className="rounded-[8px] border border-danger/30 bg-danger/5 p-4 text-sm text-danger"
                >
                  <div>平台授权状态读取失败。</div>
                  <Button
                    type="button"
                    size="compact"
                    className="mt-3"
                    onClick={() => void credentialsQuery.refetch()}
                  >
                    <RefreshCw aria-hidden="true" />
                    重试
                  </Button>
                </div>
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
                {serviceReady && fakeMode && credentialsQuery.isSuccess
                  ? platformOrder.map((platform) => {
                      const credential = credentialFor(platform);
                      if (credential === undefined) {
                        return null;
                      }
                      const meta = stateMeta[credential.state];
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
                              <span className="grid size-9 shrink-0 place-items-center rounded-[7px] bg-surface-muted text-sm font-semibold text-secondary">
                                {platformMarks[platform]}
                              </span>
                              <div className="min-w-0">
                                <h3 className="font-semibold text-ink">{platformName}</h3>
                                <p className="truncate text-xs text-muted">
                                  {credential.display_name ?? "未绑定脱敏账号"}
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
                              {meta.label}
                            </span>
                          </div>

                          {credential.state === "valid" ? (
                            <div className="mt-4 rounded-[6px] border border-success/15 bg-success/5 px-3 py-2 text-xs text-secondary">
                              已连接，正在复用本地授权
                            </div>
                          ) : null}

                          <dl className="mt-4 grid grid-cols-[88px_minmax(0,1fr)] gap-x-3 gap-y-2 text-xs">
                            <dt className="text-muted">最近检查</dt>
                            <dd className="text-right text-secondary">
                              {credential.checked_at === null
                                ? "尚未检查"
                                : formatBeijingTime(credential.checked_at)}
                            </dd>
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

                          {showQr ? (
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
                                onClick={() => mutation.mutate({ platform, state: "valid" })}
                              >
                                {platformBusy ? (
                                  <LoaderCircle aria-hidden="true" className="animate-spin" />
                                ) : (
                                  <QrCode aria-hidden="true" />
                                )}
                                模拟扫码成功
                              </Button>
                            </div>
                          ) : null}

                          {credential.state === "unknown" ? (
                            <div className="mt-4 rounded-[6px] border border-warning/20 bg-warning/5 px-3 py-2 text-xs leading-5 text-secondary">
                              状态未知不会自动要求扫码。请先重新检查连接，并保留上次已知凭证。
                            </div>
                          ) : null}
                        </article>
                      );
                    })
                  : null}
              </div>

              {serviceReady && fakeMode && credentialsQuery.isSuccess ? (
                <section
                  aria-label="Fake 授权状态控制"
                  className="mt-5 rounded-[8px] border border-border bg-surface-muted/60 p-4"
                >
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-xs font-semibold text-secondary">Fake 状态预览</h3>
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
                              disabled={mutation.isPending}
                              onChange={(event) =>
                                mutation.mutate({
                                  platform,
                                  state: event.target.value as CredentialState,
                                })
                              }
                            >
                              {previewStates.map((state) => (
                                <option key={state} value={state}>
                                  {stateMeta[state].label}
                                </option>
                              ))}
                            </select>
                            <ChevronDown
                              aria-hidden="true"
                              className="pointer-events-none absolute top-1/2 right-2.5 size-3.5 -translate-y-1/2 text-muted"
                            />
                          </div>
                          <Button
                            type="button"
                            variant="ghost"
                            size="iconCompact"
                            aria-label={`模拟检查 ${platformName}`}
                            disabled={mutation.isPending}
                            onClick={() => mutation.mutate({ platform, state: credential.state })}
                          >
                            <RefreshCw
                              aria-hidden="true"
                              className={cn(platformBusy && "animate-spin")}
                            />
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

              <p className="mt-5 text-xs leading-5 text-muted">
                正式实现将支持检查连接、扫码授权、重新授权和退出；二维码只在需要授权时显示，系统设置保留完整凭证管理。
              </p>
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
