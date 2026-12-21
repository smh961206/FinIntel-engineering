import { api, type ApiSchemas } from "./client";

export type LiveAI = ApiSchemas["LiveAISettings"];
export type LiveAIPolicy = ApiSchemas["GlobalLiveAI"] | ApiSchemas["CreatorLiveAI"];

function required(value: LiveAIPolicy | undefined) {
  if (!value) throw new Error("未收到直播自动处理配置");
  return value;
}

export async function getLiveAI(creator_id: string | undefined, signal: AbortSignal) {
  if (!creator_id) return required((await api.GET("/settings/live-ai", { signal })).data);
  const { data } = await api.GET("/creators/{creator_id}/live-ai", {
    params: { path: { creator_id } },
    signal,
  });
  return required(data);
}

export async function saveLiveAI(
  creator_id: string | undefined,
  csrf: string,
  base: LiveAIPolicy,
  settings: LiveAI | null,
) {
  const header = {
    "X-CSRF-Token": csrf,
    "If-Match": '"live-ai-revision-' + String(base.revision) + '"',
  };
  if (creator_id && "global_policy" in base) {
    const { data } = await api.PUT("/creators/{creator_id}/live-ai", {
      params: { header, path: { creator_id } },
      body: { global_revision: base.global_policy.revision, custom: settings },
    });
    return required(data);
  }
  if (creator_id || !settings || !("settings" in base)) throw new Error("配置范围不匹配");
  return required(
    (await api.PUT("/settings/live-ai", { params: { header }, body: settings })).data,
  );
}
