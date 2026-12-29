import {
  listCredentials,
  listFakeCredentials,
  type Credential,
  type CredentialPlatform,
  type CredentialState,
} from "../api/credentials";
import { queryKeys } from "../api/queryKeys";

export function credentialOptions(fakeMode: boolean) {
  return {
    queryKey: fakeMode ? queryKeys.credentials : [...queryKeys.credentials, "platform"],
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      fakeMode ? listFakeCredentials(signal) : listCredentials(signal),
    staleTime: 15_000,
  };
}

export const platformOrder: readonly CredentialPlatform[] = ["bilibili", "douyin"];
export const platformNames: Record<CredentialPlatform, string> = {
  bilibili: "B站",
  douyin: "抖音",
};
export const checkReasons: Record<NonNullable<Credential["check_reason"]>, string> = {
  UNKNOWN: "尚未取得有效的身份确认结果",
  LIMITED: "平台限频，等待冷却",
  VERIFY: "平台需要本人验证，等待再次检查",
  PERMISSION_DENIED: "平台拒绝身份检查",
  NAV_TIMEOUT: "连接超时",
  SERVER_ERROR: "平台服务暂时异常",
  NETWORK_INTERRUPTED: "网络连接中断",
  NO_RESPONSE: "未取得预期响应",
};
export function accountLabel({ state, display_name }: Credential, fakeMode: boolean) {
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

export const stateMeta: Record<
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

export function credentialLabel(credential: Credential) {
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
