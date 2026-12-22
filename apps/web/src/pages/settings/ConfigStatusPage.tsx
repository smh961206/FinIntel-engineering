import { useQuery } from "@tanstack/react-query";
import { CircleAlert, CircleCheck, KeyRound } from "lucide-react";
import { Link } from "react-router-dom";

import {
  loadDeepSeekCredential,
  loadExternalServices,
  loadFinancialCredentials,
} from "../../api/externalServices";
import { PanelHeading } from "../../components/PanelHeader";
import { ReadFailure } from "../../components/ReadFailure";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { PanelLoading } from "../../components/Loading";
import { configReadiness } from "./configReadiness";

export function ConfigStatusPage() {
  const services = useQuery({
    queryKey: ["external-services"],
    queryFn: ({ signal }) => loadExternalServices(signal),
  });
  const deepseek = useQuery({
    queryKey: ["external-services", "deepseek-credential"],
    queryFn: ({ signal }) => loadDeepSeekCredential(signal),
  });
  const financial = useQuery({
    queryKey: ["external-services", "financial-credentials"],
    queryFn: ({ signal }) => loadFinancialCredentials(signal),
  });
  if (services.isPending || deepseek.isPending || financial.isPending)
    return <PanelLoading label="读取配置状态" />;
  if (!services.data || !deepseek.data || !financial.data)
    return (
      <section className="surface-panel p-4">
        <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold">
          <CircleAlert aria-hidden className="size-5 text-warning" />
          配置状态
        </h2>
        <ReadFailure
          name="配置状态"
          message={
            services.error?.message ?? deepseek.error?.message ?? financial.error?.message ?? ""
          }
          retry={() => {
            void services.refetch();
            void deepseek.refetch();
            void financial.refetch();
          }}
          retrying={services.isFetching || deepseek.isFetching || financial.isFetching}
        />
      </section>
    );
  const readiness = configReadiness({
    services: services.data,
    deepseek: deepseek.data,
    financial: financial.data,
  });
  return (
    <div className="space-y-4">
      <section className="surface-panel px-4 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <PanelHeading icon={readiness.ready ? CircleCheck : CircleAlert}>配置状态</PanelHeading>
          <StatusBadge tone={readiness.ready ? "success" : "warning"}>
            {readiness.ready ? "配置齐全" : "配置未齐"}
          </StatusBadge>
        </div>
        <p className="mt-2 text-sm text-secondary">
          {readiness.ready
            ? "外部服务密钥已齐全，对应能力可以按已接入状态使用。"
            : "配置未齐时，录制和已有内容仍可使用。缺少密钥的直播转写、分析和财经查询会等待配置。"}
        </p>
      </section>
      <section className="surface-panel divide-y divide-border">
        {readiness.items.map((item) => (
          <div
            key={item.key}
            className="flex flex-wrap items-center justify-between gap-3 px-4 py-4"
          >
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-sm font-medium">{item.title}</h3>
                <StatusBadge tone={item.ready ? "success" : "warning"}>
                  {item.ready ? "已就绪" : "待配置"}
                </StatusBadge>
              </div>
              <p className="mt-1 text-xs text-secondary">{item.detail}</p>
            </div>
            <Button asChild size="compact" variant={item.ready ? "secondary" : "primary"}>
              <Link to="/settings/providers">
                <KeyRound aria-hidden />
                {item.ready ? "查看密钥" : "前往配置"}
              </Link>
            </Button>
          </div>
        ))}
      </section>
    </div>
  );
}
