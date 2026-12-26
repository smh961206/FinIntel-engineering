import { api, isProblemError, writeHeaders, type ApiSchemas } from "./client";
import { newIdempotencyKey } from "../lib/utils";

export type Credential = ApiSchemas["Credential"];
export type CredentialPage = ApiSchemas["CredentialPage"];
export type CredentialPlatform = Credential["platform"];
export type CredentialState = Credential["state"];

export async function listFakeCredentials(signal?: AbortSignal): Promise<CredentialPage> {
  const { data } = await api.GET("/fake/credentials", { signal: signal ?? null });
  if (data === undefined) {
    throw new Error("fake credential response was empty");
  }
  return data;
}

export async function updateFakeCredential(
  platform: CredentialPlatform,
  state: CredentialState,
  csrfToken: string,
): Promise<Credential> {
  const { data } = await api.POST("/fake/credentials/{platform}", {
    params: {
      path: { platform },
      header: {
        "X-CSRF-Token": csrfToken,
        "Idempotency-Key": newIdempotencyKey(),
      },
    },
    body: { state },
  });
  if (data === undefined) {
    throw new Error("fake credential response was empty");
  }
  return data;
}

export type AuthSession = ApiSchemas["AuthSession"];

export function isTemporaryAuthReadError(error: unknown, timedOut = false): boolean {
  return isProblemError(error)
    ? error.status === 408 || error.rateLimited || error.status >= 500
    : error instanceof TypeError || timedOut;
}

export async function listCredentials(signal: AbortSignal): Promise<CredentialPage> {
  const { data } = await api.GET("/credentials", { signal });
  if (!data) throw new Error("授权状态不可用");
  return data;
}

export async function recheckCredential(platform: CredentialPlatform, csrf: string) {
  const { data } = await api.POST("/credentials/{platform}/recheck", {
    params: {
      path: { platform },
      header: writeHeaders(csrf, newIdempotencyKey()),
    },
  });
  if (!data) throw new Error("授权检查结果不可用");
  return data;
}

export function leaseHeader(lease?: string) {
  return lease ? { "X-Handoff-Lease": lease } : {};
}

export async function startAuth(
  platform: CredentialPlatform,
  csrf: string,
  reauthorize: boolean,
  lease?: string,
) {
  const { data } = await api.POST("/auth-sessions", {
    body: { platform, reauthorize },
    headers: leaseHeader(lease),
    params: { header: writeHeaders(csrf, newIdempotencyKey()) },
  });
  if (!data) throw new Error("无法取得授权结果");
  return data;
}

export async function getAuth(session_id: string, signal: AbortSignal, lease?: string) {
  const { data } = await api.GET("/auth-sessions/{session_id}", {
    params: { path: { session_id } },
    headers: leaseHeader(lease),
    signal,
  });
  if (!data) throw new Error("授权会话不存在");
  return data;
}

export async function cancelAuth(session_id: string, csrf: string, lease?: string) {
  await api.POST("/auth-sessions/{session_id}/cancel", {
    headers: leaseHeader(lease),
    keepalive: true,
    params: {
      path: { session_id },
      header: writeHeaders(csrf, newIdempotencyKey()),
    },
  });
}

export async function revokeAuth(platform: CredentialPlatform, csrf: string) {
  await api.POST("/credentials/{platform}/revoke", {
    params: {
      path: { platform },
      header: writeHeaders(csrf, newIdempotencyKey()),
    },
  });
}
