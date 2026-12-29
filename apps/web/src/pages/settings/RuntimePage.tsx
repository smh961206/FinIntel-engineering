import { useIsMutating, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, SlidersHorizontal } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import {
  loadDeepSeekCredential,
  loadRuntimeConfig,
  type ExternalServicesState,
  type RuntimeServiceKey,
  type ServiceCatalogEntry,
  type RuntimeServiceState,
} from "../../api/externalServices";
import { PanelLoading } from "../../components/Loading";
import { PanelHeading } from "../../components/PanelHeader";
import { ReadFailure } from "../../components/ReadFailure";
import { readServiceTarget } from "../../components/settingsNavigation";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../../components/ui/dialog";
import { formatBeijingTime } from "../../lib/utils";
import { useTabState } from "../../stores/tabState";
import {
  configurationItems,
  readinessTone,
  supportsRuntime,
  type ReadinessItem,
} from "./configReadiness";
import { runtimeChanges } from "./runtimeChanges";
import { useOverview } from "./systemQueries";
import { ServiceRuntimeConfig } from "./ServiceRuntimeConfig";

function RuntimeRow({
  service,
  serviceKey,
  state,
  activity,
  item,
}: {
  service: ServiceCatalogEntry;
  serviceKey: RuntimeServiceKey;
  state: RuntimeServiceState | undefined;
  activity: ExternalServicesState["activity"] | undefined;
  item: ReadinessItem | undefined;
}) {
  const [draft] = useTabState<unknown>("service-runtime-draft:" + serviceKey, null);
  const [edit, setEdit] = useState(false);
  const saving =
    useIsMutating({ mutationKey: ["save-draft", "service-runtime-draft:" + serviceKey] }) > 0;
  const previous = state?.versions.find(
    (version) => version.key === serviceKey && version.revision === state.loaded_revision,
  );
  const changes =
    state && previous && state.loaded_revision !== state.published.revision
      ? runtimeChanges(previous.values, state.published.values)
      : [];
  const editable =
    (!!state && state.published.key === serviceKey) || (!state && serviceKey === "deepseek.pro");
  return (
    <div className="px-4 py-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 flex-1 basis-48 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-medium">{service.name}</h3>
            <StatusBadge tone={item ? readinessTone(item.status) : "neutral"}>
              {item?.status ?? "未发布"}
            </StatusBadge>
            {!!draft && <StatusBadge tone="warning">有未发布参数</StatusBadge>}
          </div>
          <p className="wrap-anywhere text-xs leading-5 text-secondary">
            {item?.detail ?? "尚未设置计费参数"}
            {state?.published.values.price_version &&
              " · 价目 " + state.published.values.price_version}
          </p>
        </div>
        {editable ? (
          <Dialog
            open={edit}
            onOpenChange={(value) => {
              if (!saving) setEdit(value);
            }}
          >
            <DialogTrigger asChild>
              <Button
                size="compact"
                data-service-target={serviceKey}
                aria-label={service.name + " 编辑参数"}
                className="pointer-coarse:min-h-11"
              >
                编辑参数
              </Button>
            </DialogTrigger>
            {edit && (
              <DialogContent
                motion="right-sheet"
                className="w-full sm:w-[min(42rem,100vw)]"
                onInteractOutside={(event) => event.preventDefault()}
              >
                <DialogHeader>
                  <DialogTitle icon={SlidersHorizontal}>{service.name} 参数</DialogTitle>
                  <DialogDescription>
                    发布前可核对差异。关闭后保留本标签内未发布的参数。
                  </DialogDescription>
                </DialogHeader>
                <DialogBody>
                  <ServiceRuntimeConfig serviceKey={serviceKey} activity={activity} />
                </DialogBody>
              </DialogContent>
            )}
          </Dialog>
        ) : (
          <span tabIndex={-1} data-service-target={serviceKey} className="text-xs text-warning">
            配置不完整，暂不可编辑
          </span>
        )}
      </div>
      {changes.length > 0 && (
        <details className="mt-2 text-xs leading-5">
          <summary className="cursor-pointer text-accent">
            查看待加载的 {changes.length} 项变更
          </summary>
          {changes.map((row) => (
            <p key={row.field} className="mt-1 wrap-anywhere text-secondary">
              {row.field} · {row.from} → {row.to}
            </p>
          ))}
        </details>
      )}
    </div>
  );
}

export function RuntimePage({ data }: { data: ExternalServicesState }) {
  const client = useQueryClient();
  const overview = useOverview();
  const rules = overview.data?.limits;
  const [params] = useSearchParams();
  const location = useLocation();
  const target = readServiceTarget(params);
  const origin: unknown = location.state;
  const fromStatus =
    origin && typeof origin === "object" && "from" in origin && origin.from === "config-status";
  const shared = useQuery({
    queryKey: ["external-services", "deepseek-credential"],
    queryFn: ({ signal }) => loadDeepSeekCredential(signal),
    staleTime: 30000,
  });
  const configured = shared.isSuccess && !shared.isPaused && shared.data.credential_configured;
  const runtime = useQuery({
    queryKey: ["external-services", "runtime-config"],
    queryFn: ({ signal }) => loadRuntimeConfig(signal),
    enabled: configured,
    staleTime: 30000,
  });
  const rows = runtime.isSuccess && !runtime.isPaused ? runtime.data : undefined;
  const items =
    rows && shared.data
      ? configurationItems(data.a_share_provider, shared.data, [], rows, data.catalog)
      : [];
  const content = useRef<HTMLDivElement>(null);
  const visited = useRef<string | null>(null);
  const services = data.catalog.filter(
    (service) => service.provider === "deepseek" && supportsRuntime(service.key),
  );
  useEffect(() => {
    if (!target || !rows || !configured || visited.current === location.key) return;
    const button = content.current?.querySelector<HTMLElement>(
      '[data-service-target="' + target + '"]',
    );
    if (button) {
      visited.current = location.key;
      button.focus({ preventScroll: true });
      button.scrollIntoView({ block: "nearest" });
    }
  }, [target, rows, configured, location.key]);
  return (
    <div className="space-y-4" ref={content}>
      {!!fromStatus && target && (
        <Button asChild variant="ghost" size="compact">
          <Link to="/settings/status" state={{ configTarget: target }}>
            <ArrowLeft aria-hidden />
            返回系统概况
          </Link>
        </Button>
      )}
      {params.has("service") && !services.some((s) => s.key === target) && (
        <p role="alert" className="text-sm text-warning">
          无法定位该服务，请核对服务目录。
        </p>
      )}
      <section className="surface-panel divide-y divide-border">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
          <PanelHeading icon={SlidersHorizontal}>运行配置</PanelHeading>
          {configured && (
            <Link
              to="/settings/providers"
              className="inline-flex items-center text-xs text-accent hover:underline pointer-coarse:min-h-11"
            >
              管理密钥
            </Link>
          )}
        </div>
        {shared.isError || shared.isPaused ? (
          <div className="p-4">
            <ReadFailure name="共享密钥" retry={() => void shared.refetch()} />
          </div>
        ) : shared.isPending ? (
          <PanelLoading label="读取凭据状态" />
        ) : !configured ? (
          <div className="flex flex-wrap items-center justify-between gap-2 p-4 text-sm">
            <p>配置 DeepSeek 共享密钥后，可发布转写和文本服务参数。</p>
            <Button size="compact" asChild variant="primary">
              <Link to="/settings/providers?service=deepseek">配置密钥</Link>
            </Button>
          </div>
        ) : runtime.isError || runtime.isPaused || !services.length ? (
          <div className="p-4">
            <ReadFailure
              name="运行配置"
              retry={() => void client.invalidateQueries({ queryKey: ["external-services"] })}
            />
          </div>
        ) : !rows ? (
          <PanelLoading label="读取运行参数" />
        ) : (
          services.map(
            (service) =>
              supportsRuntime(service.key) && (
                <RuntimeRow
                  key={service.key}
                  serviceKey={service.key}
                  service={service}
                  state={rows.find((row) => row.key === service.key)}
                  item={items.find((row) => row.target === service.key)}
                  activity={data.activity?.filter((a) =>
                    service.registration_ids.includes(a.registration_id),
                  )}
                />
              ),
          )
        )}
        {configured && rows && (
          <p className="px-4 py-3 text-xs leading-5 text-secondary">
            加载版本来自后台共享记录，尚未逐个核验工作进程。
            {data.as_of && " 更新于 " + formatBeijingTime(data.as_of)}
          </p>
        )}
      </section>
      <section className="surface-panel divide-y divide-border text-sm">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
          <div className="space-y-1">
            <h3 className="font-medium">财经数据来源</h3>
            <p className="text-xs text-secondary">
              A 股 · {data.a_share_provider === "hithink" ? "同花顺" : "Tushare"} · 已发布 V
              {data.published.revision}
            </p>
          </div>
          <Button size="compact" asChild>
            <Link to="/settings/providers">调整来源</Link>
          </Button>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
          <h3 className="font-medium">场景模型与评测</h3>
          <Button size="compact" asChild>
            <Link to="/prompts">提示词工程</Link>
          </Button>
        </div>
      </section>
      <details className="surface-panel text-sm">
        <summary className="min-h-11 cursor-pointer px-4 py-3 font-medium">本机运行规则</summary>
        <div className="space-y-2 border-t border-border p-4 text-secondary">
          {overview.isError || overview.isPaused ? (
            <ReadFailure name="本机运行规则" retry={() => void overview.refetch()} />
          ) : rules ? (
            <>
              <p>
                最多同时录制 {rules.recordings} 场。每场最多并行 {rules.asr_per_session}{" "}
                个转写任务、{rules.timeline_per_session} 个时间轴任务。
              </p>
              <p>
                任务最多重试 {rules.retry_max_attempts} 次，心跳间隔 {rules.heartbeat_seconds}{" "}
                秒，租约超时 {rules.lease_timeout_seconds} 秒。
              </p>
              <p className="text-xs">
                当前 API 读取的配置，仅供查看。各后台进程的实际加载情况待核验。
              </p>
            </>
          ) : (
            <p role="status">正在读取本机运行规则…</p>
          )}
        </div>
      </details>
    </div>
  );
}
