import type {
  ExternalServicesState,
  FinancialCredentialState,
  SharedCredentialState,
} from "../../api/externalServices";

export type ReadinessItem = {
  key: "deepseek" | "a_share" | "longbridge";
  title: string;
  ready: boolean;
  detail: string;
};

export function deepSeekReady(state: SharedCredentialState | undefined) {
  return (
    !!state?.credential_configured &&
    !!state.loaded_revision &&
    state.loaded_revision === state.published_revision
  );
}

export function financialReady(
  items: FinancialCredentialState[] | undefined,
  provider: FinancialCredentialState["provider"],
) {
  return (items?.find((item) => item.provider === provider)?.revision ?? 0) > 0;
}

export function configReadiness(input: {
  services: ExternalServicesState | undefined;
  deepseek: SharedCredentialState | undefined;
  financial: FinancialCredentialState[] | undefined;
}): { ready: boolean; items: ReadinessItem[] } {
  const source = input.services?.a_share_provider ?? "hithink";
  const sourceName = source === "tushare" ? "Tushare" : "同花顺 Financial-API";
  const items: ReadinessItem[] = [
    {
      key: "deepseek",
      title: "DeepSeek 密钥",
      ready: deepSeekReady(input.deepseek),
      detail: !input.deepseek?.credential_configured
        ? "尚未配置共享密钥"
        : deepSeekReady(input.deepseek)
          ? "后台已加载"
          : "已保存，等待后台加载",
    },
    {
      key: "a_share",
      title: "A 股数据源",
      ready: financialReady(input.financial, source),
      detail: financialReady(input.financial, source)
        ? `${sourceName} 凭据已保存`
        : `${sourceName} 尚未配置凭据`,
    },
    {
      key: "longbridge",
      title: "Longbridge",
      ready: financialReady(input.financial, "longbridge"),
      detail: financialReady(input.financial, "longbridge") ? "凭据已保存" : "尚未配置凭据",
    },
  ];
  return { ready: items.every((item) => item.ready), items };
}
