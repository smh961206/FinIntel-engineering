import { api, type ApiSchemas, writeHeaders } from "./client";

export type ServicePolicy = ApiSchemas["ExternalServicePolicy"];
export type PolicyVersion = ApiSchemas["ExternalServicePolicyVersion"];
export type ServiceCatalogEntry = ApiSchemas["ExternalServiceCatalogEntry"];
export type ServiceRegistration = ApiSchemas["ExternalServiceRegistration"];
export type ServiceUsage = ApiSchemas["ExternalServiceUsage"];
export type ExternalServicesState = ApiSchemas["ExternalServicesState"];

function required<T>(value: T | undefined): T {
  if (!value) throw new Error("外部服务管理接口未返回数据");
  return value;
}

export async function loadExternalServices(signal: AbortSignal) {
  return required((await api.GET("/external-services", { signal })).data);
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
