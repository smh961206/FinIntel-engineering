import { supportsRuntime } from "./configReadiness";
import { useTabState } from "../../stores/tabState";
import { CodeXml } from "lucide-react";
import type { ExternalServicesState, ServiceCatalogEntry } from "../../api/externalServices";
import { PanelHeading } from "../../components/PanelHeader";
import { StatusBadge } from "../../components/ui/badge";
import { formatBeijingTime, formatMoney } from "../../lib/utils";
import { readinessTone, type ReadinessItem } from "./configReadiness";
import { Link } from "react-router-dom";

const priceFields = [
  ["rate_per_hour", "每小时"],
  ["input_per_million", "百万输入 Token"],
  ["output_per_million", "百万输出 Token"],
] as const;

export function ServiceDetails({
  service,
  data,
  readiness,
  credential,
}: {
  service: ServiceCatalogEntry;
  data: ExternalServicesState;
  readiness?: ReadinessItem | undefined;
  credential: string;
}) {
  const runtime = supportsRuntime(service.key) ? service.key : null;
  const [pending] = useTabState<unknown>("service-runtime-draft:" + service.key, null);
  const registrations = data.providers.filter(
    (row) => service.registration_ids.includes(row.id) && row.provider === service.provider,
  );
  const activity = data.activity?.filter((row) =>
    registrations.some((reg) => reg.id === row.registration_id),
  );
  const latest = activity
    ?.map((row) => row.last_success_at)
    .filter((stamp): stamp is string => !!stamp)
    .sort((a, b) => Date.parse(b) - Date.parse(a))[0];
  const models = [...new Set([...service.model_ids, ...registrations.map((row) => row.model_id)])];
  const ai = service.category === "ai";
  return (
    <div className={ai ? "min-w-0 px-4 py-3" : "min-w-0 py-2"}>
      {ai && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-medium">{service.name}</h3>
            {runtime && readiness ? (
              <StatusBadge tone={readinessTone(readiness.status)}>{readiness.status}</StatusBadge>
            ) : (
              <StatusBadge tone={service.registered_active ? "warning" : "neutral"}>
                {service.registered_active ? "状态待确认" : "待接入"}
              </StatusBadge>
            )}
            {!!pending && <StatusBadge tone="warning">有未发布参数</StatusBadge>}
            {models.length > 0 && (
              <span className="text-xs text-muted wrap-anywhere">{models.join("、")}</span>
            )}
          </div>
          <p className="mt-1 text-xs leading-5 text-secondary">{service.purpose}</p>
          {readiness && <p className="mt-1 text-xs text-secondary">{readiness.detail}</p>}
        </>
      )}
      <details className="group mt-1 min-w-0 text-sm">
        <summary
          data-service-target={runtime ?? undefined}
          className="cursor-pointer rounded-control py-2 text-xs font-medium text-accent focus-visible:outline-accent pointer-coarse:min-h-11"
        >
          <PanelHeading as="span" icon={CodeXml} className="inline-flex align-middle text-xs">
            接口与计费详情
          </PanelHeading>
        </summary>
        <dl className="mb-3 grid grid-cols-[5.5rem_minmax(0,1fr)] gap-x-3 gap-y-2 rounded-lg bg-surface-muted/60 p-3 text-xs leading-5 [&_dd]:wrap-anywhere [&_dt]:text-secondary">
          <dt>服务登记</dt>
          <dd>
            {registrations.length
              ? "已登记 " + String(registrations.length) + " 项"
              : "仅有服务目录"}
          </dd>
          <dt>接入状态</dt>
          <dd>
            {service.registered_active ? "登记已启用" : "待接入"}
            {service.qualification && " · " + service.qualification}
          </dd>
          <dt>凭据配置</dt>
          <dd>{credential}</dd>
          {ai && (
            <>
              <dt>后台加载</dt>
              <dd>{readiness?.detail ?? "暂无可核验的加载记录"}</dd>
            </>
          )}
          <dt>最近真实成功</dt>
          <dd>{latest ? formatBeijingTime(latest) + " · 历史调用" : "暂无可核验记录"}</dd>
          <dt>正式验收</dt>
          <dd>未取得正式验收结论{service.poc && " · 相关验证 " + service.poc}</dd>
          <dt>接口地址</dt>
          <dd>{service.endpoint}</dd>
          {ai && (
            <>
              <dt>模型设置</dt>
              <dd>场景选择和模型参数在提示词工程中管理。</dd>
            </>
          )}
          {ai &&
            registrations.map((registration) => {
              const { pricing } = registration;
              return (
                <div key={registration.id} className="col-span-2 border-t border-border pt-2">
                  <p className="font-medium">登记价目 · {registration.model_id}</p>
                  <p className="text-secondary">价格版本 {pricing.price_version ?? "未记录"}</p>
                  {priceFields.map(([field, label]) => {
                    const price = pricing[field];
                    return price ? (
                      <p key={field} className="text-secondary">
                        {label} {formatMoney(price, pricing.currency || "CNY", "exact")}
                      </p>
                    ) : null;
                  })}
                </div>
              );
            })}
          {ai && !registrations.length && (
            <dd className="col-span-2 text-secondary">暂无计费单价</dd>
          )}
        </dl>
        {runtime && (
          <Link
            className="inline-flex min-h-9 items-center text-sm text-accent hover:underline pointer-coarse:min-h-11"
            to={"/settings/runtime?service=" + runtime}
          >
            编辑运行参数
          </Link>
        )}
      </details>
    </div>
  );
}

export function CredentialImpact({
  data,
  provider,
}: {
  data: ExternalServicesState;
  provider: string;
}) {
  const services = data.catalog.filter((service) => service.provider === provider);
  const records = data.activity?.filter((row) =>
    data.providers.some(
      (reg) =>
        reg.provider === provider && reg.id === row.registration_id && (row.pending || row.unknown),
    ),
  );
  return (
    <div className="mt-3 space-y-1 rounded-lg bg-surface-muted p-3 text-xs leading-5 text-secondary">
      <p>关联服务 · {services.map((s) => s.name).join("、") || "未取得服务目录"}</p>
      {!records ? (
        <p>在途调用和待对账笔数暂时无法核实。</p>
      ) : records.length ? (
        records.map((row) => (
          <p key={row.registration_id} className="text-warning">
            {data.providers.find((reg) => reg.id === row.registration_id)?.model_id} · 在途{" "}
            {row.pending} 笔 · 待对账 {row.unknown} 笔
          </p>
        ))
      ) : (
        <p>当前快照未见在途或待对账调用。</p>
      )}
      {provider === "deepseek" && (
        <p>未完成任务可能延后后台切换，原任务和账单保留历史版本。回退参数不会恢复旧密钥。</p>
      )}
      <p>仅核对本机登录会话，不会主动测试连接或发起付费请求。</p>
    </div>
  );
}
