import { api, type ApiSchemas, writeHeaders } from "./client";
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

export const runtimeSettingsKey = ["system", "runtime-settings"] as const;
export type RuntimeSettings = ApiSchemas["RuntimeSettings"];
export type RuntimeSettingWrite = ApiSchemas["RuntimeSettingWrite"];
export type RuntimeSettingKey = ApiSchemas["RuntimeSettingKey"];

function checkedRuntime(data: RuntimeSettings | undefined) {
  if (
    !data ||
    !Number.isInteger(data.revision) ||
    !Array.isArray(data.history) ||
    !Array.isArray(data.rules) ||
    data.rules.length !== 3 ||
    !["poll_seconds", "asr_per_session", "ai_retries"].every((key) =>
      data.rules.some(
        (rule) =>
          rule.key === key &&
          [rule.value, rule.minimum, rule.maximum, rule.default_value].every(Number.isInteger),
      ),
    )
  )
    throw new Error("运行设置不完整");
  return data;
}

export async function getRuntimeSettings(signal: AbortSignal) {
  return checkedRuntime((await api.GET("/system/runtime-settings", { signal })).data);
}

export async function publishRuntimeSetting(body: RuntimeSettingWrite, csrf: string, key: string) {
  return checkedRuntime(
    (
      await api.POST("/system/runtime-settings", {
        params: { header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}
