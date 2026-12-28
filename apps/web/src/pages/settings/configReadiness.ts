import { useQuery } from "@tanstack/react-query";
import {
  loadDeepSeekCredential,
  loadExternalServices,
  loadFinancialCredentials,
  loadRuntimeConfig,
  type FinancialCredentialState,
  type SharedCredentialState,
  type RuntimeServiceState,
} from "../../api/externalServices";

type Result = "未配置" | "已保存，待生效" | "已生效" | "配置异常" | "状态待确认";
type Item = { title: string; status: Result; detail: string };

export function financialReady(
  items: FinancialCredentialState[] | undefined,
  provider: FinancialCredentialState["provider"],
) {
  return (items?.find((item) => item.provider === provider)?.revision ?? 0) > 0;
}

export function versionStatus(published: number | null, loaded: number | null): Result {
  if (published === null) return "状态待确认";
  if (loaded !== null && loaded > published) return "配置异常";
  return loaded === published ? "已生效" : "已保存，待生效";
}

function versionItem(title: string, published: number | null, loaded: number | null): Item {
  const status = versionStatus(published, loaded);
  const current = loaded ? "后台使用 V" + String(loaded) : "等待后台加载";
  return {
    title,
    status,
    detail: published ? "已发布 V" + String(published) + " · " + current : "尚未取得发布版本",
  };
}

export function configurationItems(
  source: "hithink" | "tushare",
  key: SharedCredentialState,
  financial: FinancialCredentialState[],
  runtime: RuntimeServiceState[] | undefined,
): Item[] {
  const items: Item[] = [
    key.credential_configured
      ? versionItem("DeepSeek 密钥", key.published_revision, key.loaded_revision)
      : { title: "DeepSeek 密钥", status: "未配置", detail: "尚未配置共享密钥" },
  ];
  if (key.credential_configured) {
    for (const name of ["deepseek.asr", "deepseek.flash", "deepseek.pro"] as const) {
      const service = runtime?.find((r) => r.key === name);
      const title = {
        "deepseek.asr": "语音转写",
        "deepseek.flash": "DeepSeek Flash",
        "deepseek.pro": "DeepSeek Pro",
      }[name];
      if (!service) {
        if (name !== "deepseek.pro")
          items.push({ title, status: "状态待确认", detail: "未取得运行配置" });
        continue;
      }
      const item = versionItem(title, service.published.revision, service.loaded_revision);
      if (!service.published.credential_configured || service.published.key !== service.key) {
        item.status = "配置异常";
        item.detail = "请核对服务与密钥配置";
      } else if (item.status === "已生效" && items[0]?.status !== "已生效") {
        item.status = items[0]?.status ?? "状态待确认";
        item.detail += " · 请核对共享密钥";
      }
      items.push(item);
    }
  }
  for (const provider of [source, "longbridge"] as const) {
    const name =
      provider === "hithink"
        ? "同花顺 Financial-API"
        : provider === "tushare"
          ? "Tushare"
          : "Longbridge";
    const record = financial.find((item) => item.provider === provider);
    items.push({
      title: provider === "longbridge" ? name : "A 股数据源",
      status: record?.revision === 0 ? "未配置" : "状态待确认",
      detail: !record
        ? name + " 未取得凭据状态"
        : record.revision
          ? name + " 凭据已保存，暂无后台加载证据"
          : name + " 尚未配置凭据",
    });
  }
  return items;
}

export function useReadiness(enabled = true) {
  const options = { enabled, refetchInterval: 30000 };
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
    enabled: needsRuntime,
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
                  : "配置已生效";
  return {
    items,
    label,
    loading: label === "检查配置中",
    retrying: queries.some((q) => q.isFetching),
    retry: () => {
      for (const q of queries) void q.refetch();
    },
  };
}
