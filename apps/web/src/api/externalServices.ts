import type { operations } from "./schema";
import { api, type ApiSchemas, writeHeaders } from "./client";

export type ServicePolicy = ApiSchemas["ExternalServicePolicy"];
export type PolicyVersion = ApiSchemas["ExternalServicePolicyVersion"];
export type ServiceCatalogEntry = ApiSchemas["ExternalServiceCatalogEntry"];
export type ServiceRegistration = ApiSchemas["ExternalServiceRegistration"];
export type ServiceUsage = ApiSchemas["ExternalServiceUsage"];
export type ExternalServicesState = ApiSchemas["ExternalServicesState"];

export const externalServicesQueryKey = ["external-services"] as const;

function required<T>(value: T | undefined): T {
  if (!value) throw new Error("外部服务管理接口未返回数据");
  return value;
}

export async function loadExternalServices(signal: AbortSignal) {
  return required((await api.GET("/external-services", { signal })).data);
}

export type UsageQuery = NonNullable<operations["listExternalServiceUsage"]["parameters"]["query"]>;

export async function loadServiceUsage(query: UsageQuery, signal: AbortSignal) {
  return required((await api.GET("/external-services/usage", { params: { query }, signal })).data);
}

export async function loadPolicyHistory(signal: AbortSignal) {
  return required((await api.GET("/external-services/versions", { signal })).data);
}

export async function publishExternalPolicy(
  baseRevision: number,
  policy: ServicePolicy,
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/external-services/versions", {
        params: { header: writeHeaders(csrf, key) },
        body: { base_revision: baseRevision, policy },
      })
    ).data,
  );
}

export async function saveExternalPolicyDraft(
  baseRevision: number,
  policy: ServicePolicy,
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/external-services/drafts", {
        params: { header: writeHeaders(csrf, key) },
        body: { base_revision: baseRevision, policy },
      })
    ).data,
  );
}

export async function publishExternalPolicyDraft(revision: number, csrf: string, key: string) {
  return required(
    (
      await api.POST("/external-services/drafts/{revision}/publish", {
        params: { path: { revision }, header: writeHeaders(csrf, key) },
      })
    ).data,
  );
}

export async function discardExternalPolicyDraft(revision: number, csrf: string, key: string) {
  return required(
    (
      await api.POST("/external-services/drafts/{revision}/discard", {
        params: { path: { revision }, header: writeHeaders(csrf, key) },
      })
    ).data,
  );
}

export async function rollbackExternalPolicy(
  revision: number,
  body: ApiSchemas["ExternalServicePolicyRollbackWrite"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/external-services/versions/{revision}/rollback", {
        params: { path: { revision }, header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}

export type RuntimeServiceKey = ApiSchemas["ExternalRuntimeServiceKey"];
export type RuntimeServiceValues = ApiSchemas["ExternalRuntimeServiceValues"];
export type RuntimeServiceState = ApiSchemas["ExternalRuntimeServiceState"];

export async function loadRuntimeConfig(signal: AbortSignal) {
  return required((await api.GET("/external-services/runtime-config", { signal })).data);
}

export async function publishRuntimeConfig(
  serviceKey: RuntimeServiceKey,
  body: ApiSchemas["ExternalRuntimeServiceWrite"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/external-services/runtime-config/{service_key}", {
        params: { path: { service_key: serviceKey }, header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}

export type SharedCredentialState = ApiSchemas["ExternalSharedCredentialState"];

export async function loadDeepSeekCredential(signal: AbortSignal) {
  return required((await api.GET("/external-services/deepseek-credential", { signal })).data);
}

export async function publishDeepSeekCredential(
  body: ApiSchemas["ExternalSharedCredentialWrite"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/external-services/deepseek-credential", {
        params: { header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}

export type FinancialCredentialState = ApiSchemas["FinancialCredentialState"];

export async function loadFinancialCredentials(signal: AbortSignal) {
  return required((await api.GET("/external-services/financial-credentials", { signal })).data);
}

export async function publishFinancialCredential(
  body: ApiSchemas["FinancialCredentialWrite"],
  csrf: string,
  key: string,
) {
  return required(
    (
      await api.POST("/external-services/financial-credentials", {
        params: { header: writeHeaders(csrf, key) },
        body,
      })
    ).data,
  );
}
