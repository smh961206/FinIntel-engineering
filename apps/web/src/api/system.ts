import { api } from "./client";
import type { CredentialPlatform } from "./credentials";

export async function getSystemOverview(signal: AbortSignal, includeMedia = false) {
  const { data } = await api.GET("/system/overview", {
    params: { query: { include_media: includeMedia } },
    signal,
  });
  const limits: unknown = data?.limits;
  if (
    !data?.checked_at ||
    typeof limits !== "object" ||
    limits === null ||
    !("recordings" in limits) ||
    !Array.isArray(data.changes) ||
    (includeMedia && !data.media)
  )
    throw new Error("系统概况不完整");
  return data;
}

export async function getSystemAccess(signal: AbortSignal) {
  const { data } = await api.GET("/system/access", { signal });
  if (!data?.created_at || !Array.isArray(data.recent_activity))
    throw new Error("当前登录信息不可用");
  return data;
}

export async function getPlatformHistory(platform: CredentialPlatform, signal: AbortSignal) {
  const { data } = await api.GET("/system/platform-history", {
    params: { query: { platform } },
    signal,
  });
  if (!Array.isArray(data?.items)) throw new Error("扫码历史不可用");
  return data.items;
}
