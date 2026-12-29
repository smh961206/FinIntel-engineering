import type { ApiSchemas } from "../../api/client";
import { useQuery } from "@tanstack/react-query";
import { queryKeys } from "../../api/queryKeys";
import { getHealth, getSnapshot, runtimeMode } from "../../api/session";
import { getSystemOverview } from "../../api/system";
import { credentialOptions } from "../../lib/platformAuthorization";
import type { ServiceState } from "../../lib/systemStatus";

// 订阅底栏的同一份结果。切换分区不会再开轮询或发起平台复验。
export function useServiceHealth() {
  const health = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => getHealth(signal),
    enabled: false,
  });
  const service: ServiceState =
    health.isError || health.isPaused
      ? "error"
      : !health.data
        ? "pending"
        : health.data.status === "ok"
          ? "ok"
          : "degraded";
  return {
    health,
    service,
    ready: service === "ok",
    fake: health.data?.status === "ok" && runtimeMode(health.data) === "fake",
  };
}

export function usePlatformStatus(fake: boolean, ready: boolean) {
  const query = useQuery({ ...credentialOptions(fake), enabled: false });
  return {
    query,
    credentials: ready && query.isSuccess && !query.isPaused ? query.data.items : undefined,
  };
}

export function useSystemSnapshot() {
  const query = useQuery({
    queryKey: queryKeys.snapshot,
    queryFn: ({ signal }) => getSnapshot(signal),
    enabled: false,
  });
  return { query, snapshot: query.isSuccess && !query.isPaused ? query.data : undefined };
}

export function useOverview(includeMedia = false, enabled = true) {
  return useQuery({
    queryKey: ["system", "overview", includeMedia],
    enabled,
    queryFn: ({ signal }) => getSystemOverview(signal, includeMedia),
    staleTime: 30_000,
    retry: false,
  });
}

export function verifiedBackup(data: ApiSchemas["SystemOverview"] | undefined) {
  const record = data?.backup;
  if (
    record?.state !== "succeeded" ||
    !record.finished_at ||
    record.finished_at !== data?.last_backup_at
  )
    return;
  return record.local_database_verified_at;
}
