import { api, type ApiSchemas } from "./client";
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
