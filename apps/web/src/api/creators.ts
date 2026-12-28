import type { operations, paths } from "./schema";
import { api, type ApiSchemas, writeHeaders } from "./client";

export type Creator = ApiSchemas["Creator"];
export type Account = ApiSchemas["Account"];

function required<T>(data: T | undefined): T {
  if (!data) throw new Error("博主服务未返回数据");
  return data;
}

export async function listCreators(
  cursor: string | null,
  signal: AbortSignal,
  q?: string,
  limit?: number,
  status?: NonNullable<operations["listCreators"]["parameters"]["query"]>["status"],
) {
  const { data } = await api.GET("/creators", {
    params: {
      query: {
        ...(status ? { status } : {}),
        ...(cursor ? { cursor } : {}),
        ...(q ? { q } : {}),
        ...(limit === undefined ? {} : { limit }),
      },
    },
    signal,
  });
  return required(data);
}

export async function readCreator(creator_id: string, signal: AbortSignal) {
  const params = { path: { creator_id } };
  return required((await api.GET("/creators/{creator_id}", { params, signal })).data);
}

export async function creatorDetail(creator_id: string, signal: AbortSignal) {
  const params = { path: { creator_id } };
  const [creator, accounts] = await Promise.all([
    readCreator(creator_id, signal),
    api.GET("/creators/{creator_id}/accounts", { params, signal }),
  ]);
  return { creator, accounts: required(accounts.data).items };
}

export async function createCreator(name: string, csrf: string, key: string) {
  const { data } = await api.POST("/creators", {
    params: { header: writeHeaders(csrf, key) },
    body: { name, active: true },
  });
  return required(data);
}

function version(csrf: string, kind: "creator" | "account", revision: number) {
  return { "X-CSRF-Token": csrf, "If-Match": '"' + kind + "-revision-" + String(revision) + '"' };
}

export async function editCreator(
  creator: Creator,
  csrf: string,
  body: ApiSchemas["CreatorPatch"],
) {
  const { data } = await api.PATCH("/creators/{creator_id}", {
    params: {
      path: { creator_id: creator.id },
      header: version(csrf, "creator", creator.revision),
    },
    body,
  });
  return required(data);
}

export async function selectLive(creator: Creator, csrf: string, account_id: string | null) {
  const { data } = await api.PATCH("/creators/{creator_id}/live-platform", {
    params: {
      path: { creator_id: creator.id },
      header: version(csrf, "creator", creator.revision),
    },
    body: { account_id },
  });
  return required(data);
}

export async function setLiveMonitor(account: Account, csrf: string) {
  const { data } = await api.PATCH("/accounts/{account_id}", {
    params: {
      path: { account_id: account.id },
      header: version(csrf, "account", account.revision),
    },
    body: { live_enabled: !account.live_enabled },
  });
  return required(data);
}

export async function saveManualRoom(account: Account, csrf: string, room: string) {
  const { data } = await api.PATCH("/accounts/{account_id}", {
    params: {
      path: { account_id: account.id },
      header: version(csrf, "account", account.revision),
    },
    body: { manual_room_id: room },
  });
  return required(data);
}

export async function setPublications(account: Account, csrf: string) {
  const { data } = await api.PATCH("/accounts/{account_id}", {
    params: {
      path: { account_id: account.id },
      header: version(csrf, "account", account.revision),
    },
    body: { publication_enabled: !account.publication_enabled },
  });
  return required(data);
}

export async function bindAccount(
  creator_id: string,
  csrf: string,
  key: string,
  body: ApiSchemas["AccountWrite"],
) {
  const { data } = await api.POST("/creators/{creator_id}/accounts", {
    params: { path: { creator_id }, header: writeHeaders(csrf, key) },
    body,
  });
  return required(data);
}

export async function refreshBinding(account: Account, csrf: string, key: string) {
  const { data } = await api.POST("/accounts/{account_id}/room-binding/refresh", {
    params: {
      path: { account_id: account.id },
      header: { ...version(csrf, "account", account.revision), "Idempotency-Key": key },
    },
  });
  return required(data);
}

// 使用原生图片懒加载，地址始终指向本机接口。
export function avatarUrl(accountId: string) {
  const path = "/accounts/{account_id}/avatar" satisfies keyof paths;
  return "/api/v1" + path.replace("{account_id}", encodeURIComponent(accountId));
}

export async function archiveCreator(creator: Creator, csrf: string) {
  const { response } = await api.DELETE("/creators/{creator_id}", {
    params: {
      path: { creator_id: creator.id },
      header: version(csrf, "creator", creator.revision),
    },
  });
  if (response.status !== 204) throw new Error("未收到归档确认");
}

export async function unlinkAccount(account: Account, csrf: string) {
  const { response } = await api.DELETE("/accounts/{account_id}", {
    params: {
      path: { account_id: account.id },
      header: version(csrf, "account", account.revision),
    },
  });
  if (response.status !== 204) throw new Error("未收到解绑确认");
}

export type ReplacementPreview = ApiSchemas["ReplacementPreview"];

export async function previewReplacement(
  account: Account,
  csrf: string,
  key: string,
  profile_url: string,
  session_id: string,
) {
  const { data } = await api.POST("/creators/{creator_id}/accounts/{account_id}/replace/preview", {
    params: {
      path: { creator_id: account.creator_id, account_id: account.id },
      header: { ...version(csrf, "account", account.revision), "Idempotency-Key": key },
    },
    body: { platform: account.platform, profile_url, session_id },
  });
  if (!data || data.session_id !== session_id || !data.uid || !data.run_id || !data.external_id)
    throw new Error("未取得有效核验结果");
  return data;
}

export async function replaceAccount(
  account: Account,
  csrf: string,
  key: string,
  profile_url: string,
  confirm_stop?: ReplacementPreview,
) {
  const { data } = await api.POST("/creators/{creator_id}/accounts/{account_id}/replace", {
    params: {
      path: { creator_id: account.creator_id, account_id: account.id },
      header: { ...version(csrf, "account", account.revision), "Idempotency-Key": key },
    },
    body: { platform: account.platform, profile_url, ...(confirm_stop && { confirm_stop }) },
  });
  return required(data);
}

export async function setAfterLive(creator: Creator, csrf: string, body: ApiSchemas["AfterLive"]) {
  const { data } = await api.PUT("/creators/{creator_id}/after-live", {
    params: {
      path: { creator_id: creator.id },
      header: version(csrf, "creator", creator.revision),
    },
    body,
  });
  return required(data);
}

export async function previewCreatorProfile(
  body: ApiSchemas["AccountProfile"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/creators/from-profile/preview", {
        params: { header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}

export async function addCreatorFromProfile(
  body: ApiSchemas["CreatorProfileAdd"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/creators/from-profile", {
        params: { header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}
