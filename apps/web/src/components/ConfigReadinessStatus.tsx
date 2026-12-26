import { useQuery } from "@tanstack/react-query";
import { CircleAlert, CircleCheck } from "lucide-react";
import { Link } from "react-router-dom";

import {
  loadDeepSeekCredential,
  loadExternalServices,
  loadFinancialCredentials,
} from "../api/externalServices";
import { configReadiness } from "../pages/settings/configReadiness";
import { cn } from "../lib/utils";

export function ConfigReadinessStatus({ serviceReady }: { serviceReady: boolean }) {
  const enabled = serviceReady;
  const services = useQuery({
    queryKey: ["external-services"],
    queryFn: ({ signal }) => loadExternalServices(signal),
    enabled,
    refetchInterval: 30000,
  });
  const deepseek = useQuery({
    queryKey: ["external-services", "deepseek-credential"],
    queryFn: ({ signal }) => loadDeepSeekCredential(signal),
    enabled,
    refetchInterval: 30000,
  });
  const financial = useQuery({
    queryKey: ["external-services", "financial-credentials"],
    queryFn: ({ signal }) => loadFinancialCredentials(signal),
    enabled,
    refetchInterval: 30000,
  });
  const loading = enabled && (services.isPending || deepseek.isPending || financial.isPending);
  const failed =
    enabled &&
    [services, deepseek, financial].some(
      (query) => query.isError || query.fetchStatus === "paused",
    );
  const readiness =
    enabled && !failed && !loading && services.data && deepseek.data && financial.data
      ? configReadiness({
          services: services.data,
          deepseek: deepseek.data,
          financial: financial.data,
        })
      : null;
  const label = !serviceReady
    ? "等待服务"
    : loading && !failed
      ? "检查配置中"
      : failed || !readiness
        ? "配置状态未知"
        : readiness.ready
          ? "配置齐全"
          : "配置未齐";
  return (
    <Link
      to="/settings/status"
      title="打开配置状态"
      aria-label={label}
      data-testid="config-readiness-trigger"
      className={cn(
        "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md px-1.5 text-xs text-secondary transition-colors hover:bg-surface-muted hover:text-accent focus-visible:outline-accent",
      )}
    >
      {readiness?.ready ? (
        <CircleCheck aria-hidden className="size-4 text-success" />
      ) : (
        <CircleAlert aria-hidden className="size-4 text-warning" />
      )}
      <span className="hidden sm:inline">{label}</span>
      <span className="sm:hidden">{readiness?.ready ? "齐全" : "配置"}</span>
    </Link>
  );
}
