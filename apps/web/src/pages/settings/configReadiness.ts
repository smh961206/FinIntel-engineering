import type { ServiceTarget } from "../../components/settingsNavigation";
import { useQuery } from "@tanstack/react-query";
import {
  loadDeepSeekCredential,
  loadExternalServices,
  loadFinancialCredentials,
  loadRuntimeConfig,
  type ExternalServicesState,
  type FinancialCredentialState,
  type SharedCredentialState,
  type RuntimeServiceState,
  type RuntimeServiceKey,
} from "../../api/externalServices";

type Result = "未配置" | "已保存，待生效" | "已生效" | "本机可读取" | "配置异常" | "状态待确认";
export type ReadinessItem = {
  target: ServiceTarget;
  title: string;
  status: Result;
  detail: string;
  unavailable?: boolean;
  publishedAt?: string | null | undefined;
};

export function readinessTone(status: Result) {
  if (status === "配置异常") return "danger";
  if (status === "已生效" || status === "本机可读取") return "success";
  return "warning";
}

export const readinessOrder: Record<Result, number> = {
  配置异常: 0,
  未配置: 1,
  "已保存，待生效": 2,
  状态待确认: 3,
  已生效: 4,
  本机可读取: 4,
};

export function versionStatus(published: number | null, loaded: number | null): Result {
  if (!published || published < 1) return "状态待确认";
  if (loaded !== null && loaded < 1) return "配置异常";
  if (loaded !== null && loaded > published) return "配置异常";
  return loaded === published ? "已生效" : "已保存，待生效";
}

function versionItem(
  target: ServiceTarget,
  title: string,
  published: number | null,
  loaded: number | null,
  publishedAt?: string | null,
  progress?: string | null,
): ReadinessItem {
  const status = versionStatus(published, loaded);
  const current = progress ?? (loaded ? "后台使用 V" + String(loaded) : "等待后台加载");
  return {
    target,
    title,
    publishedAt,
    status,
    detail: published ? "已发布 V" + String(published) + " · " + current : "尚未取得发布版本",
  };
}

export function financialReadiness(
  record: FinancialCredentialState,
): Pick<ReadinessItem, "status" | "detail"> {
  if (!record.revision) return { status: "未配置", detail: "尚未配置凭据" };
  const saved = "已加密保存 V" + String(record.revision);
  if (record.local_readable === false)
    return { status: "配置异常", detail: saved + "，本机无法读取，请检查凭据" };
  if (record.local_readable === true)
    return { status: "本机可读取", detail: saved + "，未联网验证" };
  return { status: "状态待确认", detail: saved + "，尚未核实能否读取" };
}

export function configurationItems(
  source: "hithink" | "tushare",
  key: SharedCredentialState,
  financial: FinancialCredentialState[],
  runtime: RuntimeServiceState[] | undefined,
  catalog?: ExternalServicesState["catalog"],
): ReadinessItem[] {
  const items: ReadinessItem[] = [
    key.credential_configured
      ? versionItem(
          "deepseek",
          "DeepSeek 密钥",
          key.published_revision,
          key.loaded_revision,
          key.published_at,
          key.load_progress,
        )
      : {
          target: "deepseek",
          title: "DeepSeek 密钥",
          status: "未配置",
          detail: "尚未配置共享密钥",
        },
  ];
  if (key.credential_configured) {
    for (const name of ["deepseek.asr", "deepseek.flash", "deepseek.pro"] as const) {
      const service = runtime?.find((r) => r.key === name);
      const title = {
        "deepseek.asr": "语音转写",
        "deepseek.flash": "DeepSeek Flash",
        "deepseek.pro": "DeepSeek Pro",
      }[name];
      const registration = catalog?.find((row) => row.key === name && row.provider === "deepseek");
      if (!service) {
        if (name !== "deepseek.pro" || registration?.registered_active)
          items.push({
            target: name,
            title,
            status: "状态待确认",
            detail: "未取得运行配置",
            unavailable: !registration,
          });
        continue;
      }
      const item = versionItem(
        name,
        title,
        service.published.revision,
        service.loaded_revision,
        service.published.published_at,
        service.load_progress,
      );
      item.unavailable = !registration;
      if (!service.published.credential_configured || service.published.key !== service.key) {
        item.status = "配置异常";
        item.detail = "请核对服务与密钥配置";
      } else if (registration && !registration.registered_active) {
        item.status = "配置异常";
        item.detail += " · 当前没有启用的服务登记";
      } else if (!registration && item.status === "已生效") {
        item.status = "状态待确认";
        item.detail += " · 未取得服务登记";
      } else if (items[0] && items[0].status !== "已生效" && item.status !== "配置异常") {
        if (item.status === "已生效" || items[0].status === "配置异常")
          item.status = items[0].status;
        item.detail += " · 请核对共享密钥";
      }
      items.push(item);
    }
  }
  for (const provider of [source, "longbridge"] as const) {
    const record = financial.find((item) => item.provider === provider);
    const unavailable =
      !record ||
      !catalog?.some(
        (entry) =>
          entry.provider === provider &&
          (provider !== "longbridge" || entry.key === "longbridge.financial"),
      );
    const info = record && !unavailable ? financialReadiness(record) : undefined;
    items.push({
      target: provider,
      unavailable,
      publishedAt: record?.published_at,
      title: provider === "longbridge" ? "港美股数据" : "A 股数据源",
      status: info?.status ?? "状态待确认",
      detail: info?.detail ?? "未取得凭据状态",
    });
  }
  return items;
}

export function useReadiness(enabled = true, subscribeOnly = false) {
  // 底栏负责轮询，概况只订阅同一缓存，手动核对仍可刷新。
  const options = { enabled: enabled && !subscribeOnly, refetchInterval: 30000 };
  const services = useQuery({
    ...options,
    queryKey: ["external-services"],
    queryFn: ({ signal }) => loadExternalServices(signal),
  });
  const deepseek = useQuery({
    ...options,
    queryKey: ["external-services", "deepseek-credential"],
    queryFn: ({ signal }) => loadDeepSeekCredential(signal),
  });
  const financial = useQuery({
    ...options,
    queryKey: ["external-services", "financial-credentials"],
    queryFn: ({ signal }) => loadFinancialCredentials(signal),
  });
  const needsRuntime = enabled && !!deepseek.data?.credential_configured;
  const runtime = useQuery({
    ...options,
    enabled: needsRuntime && !subscribeOnly,
    queryKey: ["external-services", "runtime-config"],
    queryFn: ({ signal }) => loadRuntimeConfig(signal),
  });
  const queries = [services, deepseek, financial, ...(needsRuntime ? [runtime] : [])];
  const loading = queries.some((q) => q.isPending);
  const failed = queries.some((q) => q.isError || q.isPaused);
  const items =
    enabled && !failed && !loading && services.data && deepseek.data && financial.data
      ? configurationItems(
          services.data.a_share_provider,
          deepseek.data,
          financial.data,
          runtime.data,
          services.data.catalog,
        )
      : [];
  const has = (status: Result) => items.some((item) => item.status === status);
  const label = !enabled
    ? "等待服务"
    : failed
      ? "配置状态未知"
      : loading
        ? "检查配置中"
        : !items.length
          ? "配置状态未知"
          : has("配置异常")
            ? "配置异常"
            : has("未配置")
              ? "配置未齐"
              : has("已保存，待生效")
                ? "配置待生效"
                : has("状态待确认")
                  ? "配置待确认"
                  : "配置已核对";
  return {
    items,
    runtime: items.length ? runtime.data : undefined,
    shared: items.length ? deepseek.data : undefined,
    financial: items.length ? financial.data : undefined,
    data: items.length ? services.data : undefined,
    billing: enabled && services.isSuccess && !services.isPaused ? services.data : undefined,
    label,
    loading: label === "检查配置中",
    retrying: queries.some((q) => q.isFetching),
    retry: () => {
      for (const q of queries) void q.refetch();
    },
  };
}

export function supportsRuntime(key: string): key is RuntimeServiceKey {
  return key === "deepseek.asr" || key === "deepseek.flash" || key === "deepseek.pro";
}
