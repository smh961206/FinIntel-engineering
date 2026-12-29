import { Textarea } from "../../components/ui/textarea";
import { formatUsage } from "../../lib/usage";
import { costSourceLabels } from "../taskBill";
import { formatMoney } from "../../lib/utils";
import { PanelHeading } from "../../components/PanelHeader";
import { GitCompareArrows, SlidersHorizontal } from "lucide-react";
import { useId, useState } from "react";
import type { ApiSchemas } from "../../api/client";
import type { ExternalServicesState, ServicePolicy } from "../../api/externalServices";
import { Badge, StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Select } from "../../components/ui/select";
import { Tabs, TabsContent } from "../../components/ui/tabs";
import { useTabState } from "../../stores/tabState";
import { SummaryProfileTabs } from "../SummaryProfileTabs";
import { summaryProfiles, type Profile } from "../summaryProfiles";
import { editorRoute, MAX_ROUTE_OUTPUT_TOKENS, routeErrors, spendByModel } from "./sceneValidation";

type Route = ApiSchemas["SceneRoute"];
type Scene = ApiSchemas["ModelScene"];
const status = { pilot: "已接入", offline: "离线接入", planned: "规划中" };

function Comparison({ route, change }: { route: Route; change: (next: Route) => void }) {
  const [sample, setSample] = useState("");
  const [flash, setFlash] = useState("");
  const [pro, setPro] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const votes = Object.values(route.comparisons);
  const count = (key: string) => votes.filter((v) => v === key).length;
  async function record(winner: "flash" | "pro" | "tie") {
    setBusy(true);
    try {
      const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(sample.trim()));
      const key = Array.from(new Uint8Array(hash), (byte) =>
        byte.toString(16).padStart(2, "0"),
      ).join("");
      if (key in route.comparisons) {
        setError("此样本已计入评测。");
        return;
      }
      change({ ...route, comparisons: { ...route.comparisons, [key]: winner } });
      setSample("");
      setPro("");
      setFlash("");
      setError("");
    } catch {
      setError("无法计算样本摘要，请使用本机地址或 HTTPS。");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="space-y-3 border-t border-border pt-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <PanelHeading icon={GitCompareArrows}>人工对照评测</PanelHeading>
        <span className="text-xs tabular-nums text-secondary" aria-live="polite">
          Flash 胜 {count("flash")} · 平局 {count("tie")} · Pro 胜 {count("pro")}
        </span>
      </div>
      <p className="text-xs leading-5 text-secondary">
        粘贴相同提示词和输入下的两份回答，无需调用模型。仅保存样本编号摘要和判定，最多 100 组。
      </p>
      <label className="grid gap-1.5 font-medium">
        样本编号
        <Input
          placeholder="输入样本编号或历史运行 ID"
          value={sample}
          onChange={(e) => setSample(e.target.value)}
        />
      </label>
      <div className="grid gap-3 @sm:grid-cols-2">
        {(["Flash", "Pro"] as const).map((m) => (
          <label key={m} className="grid min-w-0 gap-1.5 font-medium">
            {m} 输出
            <Textarea
              placeholder={`粘贴 ${m} 的回答`}
              className="min-h-28 font-normal"
              value={m === "Flash" ? flash : pro}
              onChange={(e) => (m === "Flash" ? setFlash : setPro)(e.target.value)}
            />
          </label>
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        {(["flash", "tie", "pro"] as const).map((v) => (
          <Button
            key={v}
            size="compact"
            className="grow"
            disabled={busy || !sample.trim() || !flash.trim() || !pro.trim() || votes.length >= 100}
            onClick={() => void record(v)}
          >
            {v === "tie" ? "平局" : v === "flash" ? "Flash 更好" : "Pro 更好"}
          </Button>
        ))}
        {votes.length > 0 && (
          <Button
            variant="danger"
            size="compact"
            disabled={busy}
            onClick={() => change({ ...route, comparisons: {}, upgrade_chars: 0 })}
          >
            清空评测
          </Button>
        )}
      </div>
      {error && (
        <p role="alert" className="text-xs text-danger">
          {error}
        </p>
      )}
    </div>
  );
}

export function SceneRouteEditor({
  scene,
  data,
  policy,
  update,
}: {
  scene: Scene;
  data: ExternalServicesState;
  policy: ServicePolicy;
  update: (policy: ServicePolicy) => void;
}) {
  const base = editorRoute(scene, policy);
  const [selected, setProfile] = useTabState<Profile>(
    `prompt-profile-${scene.code}`,
    "chapter_page",
  );
  const profile = summaryProfiles.find(([key]) => key === selected)?.[0] ?? "chapter_page";
  const summary = scene.code === "PT-010";
  const initial = {
    model: base.model,
    thinking: base.thinking,
    max_tokens: base.max_tokens,
    timeout_seconds: base.timeout_seconds,
    upgrade_chars: base.upgrade_chars,
    comparisons: base.comparisons,
  };
  const route = summary ? (base.profiles?.[profile] ?? initial) : base;
  const proRegistered = data.catalog.some(
    (service) => service.key === "deepseek.pro" && service.registered_active,
  );
  const requiresRegisteredPro =
    scene.integration === "pilot" || ["PT-003", "PT-004", "PT-010"].includes(scene.code);
  const proUnavailable = requiresRegisteredPro && !proRegistered;
  const waitsForPro = proUnavailable && (route.model === "pro" || route.upgrade_chars > 0);
  const fallbackNoticeId = useId();
  const errorId = useId();
  const errors = routeErrors(route);
  const save = (next: Route) =>
    update({ ...policy, routes: { ...policy.routes, [scene.code]: next } });
  const change = (next: Route) => {
    if (!summary) return save(next);
    const settings = base.profiles ?? {
      chapter_page: initial,
      chapter_merge: initial,
      overview: initial,
      detail: initial,
    };
    save({ ...base, profiles: { ...settings, [profile]: next } });
  };
  const votes = Object.values(route.comparisons);
  const better =
    votes.filter((v) => v === "pro").length > votes.filter((v) => v === "flash").length;
  const spend = spendByModel(scene, data.scene_spend);
  const description = summaryProfiles.find(([key]) => key === profile)?.[3];
  const panel = (
    <div className="space-y-4">
      <section className="space-y-3">
        <PanelHeading icon={SlidersHorizontal}>模型与参数</PanelHeading>
        <div className="grid grid-cols-1 items-start gap-3 @sm:grid-cols-2 [&_label]:grid [&_label]:min-w-0 [&_label]:gap-1.5 [&_label]:font-medium">
          <label>
            默认模型
            <Select
              className="w-full"
              aria-label="默认模型"
              aria-describedby={waitsForPro ? fallbackNoticeId : undefined}
              value={route.model}
              onChange={(e) =>
                change({
                  ...route,
                  model: e.target.value === "pro" ? "pro" : "flash",
                  upgrade_chars: 0,
                })
              }
            >
              <option value="flash">DeepSeek Flash</option>
              {!scene.vision && (
                <option value="pro" disabled={proUnavailable}>
                  DeepSeek Pro{proUnavailable ? "（待接入）" : ""}
                </option>
              )}
            </Select>
          </label>
          <label>
            深度思考
            <Select
              className="w-full"
              aria-label="深度思考"
              value={String(route.thinking)}
              onChange={(e) => change({ ...route, thinking: e.target.value === "true" })}
            >
              <option value="false">关闭</option>
              <option value="true">开启</option>
            </Select>
          </label>
          {(
            [
              ["max_tokens", "输出上限（Token）", MAX_ROUTE_OUTPUT_TOKENS],
              ["timeout_seconds", "超时（秒）", 600],
            ] as const
          ).map(([k, label, max]) => (
            <label key={k}>
              {label}
              <Input
                type="number"
                min={1}
                max={max}
                value={route[k] || ""}
                aria-invalid={!!errors[k]}
                aria-describedby={errors[k] ? `${errorId}-${k}` : undefined}
                className={
                  errors[k] ? "border-danger focus:border-danger focus:ring-danger/15" : undefined
                }
                onChange={(e) => change({ ...route, [k]: Number(e.target.value) })}
              />
              {errors[k] && (
                <span
                  id={`${errorId}-${k}`}
                  role="alert"
                  className="text-xs font-normal text-danger"
                >
                  {errors[k]}
                </span>
              )}
            </label>
          ))}
        </div>
        {waitsForPro && (
          <p
            id={fallbackNoticeId}
            role="status"
            className="rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-xs leading-5 text-warning"
          >
            当前偏好为 DeepSeek Pro，但 Pro 尚未接入；
            {route.model === "pro" ? "自动任务等待 Pro 可用。" : "达到升级阈值时等待 Pro 可用。"}
          </p>
        )}
        <p className="text-xs leading-5 text-secondary">
          深度思考可能增加耗时和费用。单次请求超时取此处与任务限制的较低值。
          {route.upgrade_chars > 0 && " 当前已启用自动升级，切换到 Pro 会关闭自动升级。"}
        </p>
      </section>
      {!scene.vision && (
        <section className="space-y-3">
          <Comparison key={`${scene.code}-${profile}`} route={route} change={change} />
          {route.model === "flash" && (
            <label className="grid gap-1.5 font-medium">
              自动升级至 Pro 的最少输入字符数
              <Input
                type="number"
                min={0}
                max={1000000}
                disabled={!better && !route.upgrade_chars}
                value={route.upgrade_chars}
                aria-invalid={!!errors.upgrade_chars}
                aria-describedby={errors.upgrade_chars ? `${errorId}-upgrade_chars` : undefined}
                className={
                  errors.upgrade_chars
                    ? "border-danger focus:border-danger focus:ring-danger/15"
                    : undefined
                }
                onChange={(e) => change({ ...route, upgrade_chars: Number(e.target.value) })}
              />
              {errors.upgrade_chars && (
                <span
                  id={`${errorId}-upgrade_chars`}
                  role="alert"
                  className="text-xs font-normal text-danger"
                >
                  {errors.upgrade_chars}
                </span>
              )}
              <span className="text-xs text-secondary">
                填 0 始终用 Flash。Pro 胜场更多时，可设置提示词与输入内容的合计字符阈值。
              </span>
            </label>
          )}
        </section>
      )}
      <div className="border-t border-border pt-4">
        <Button
          size="compact"
          disabled={!policy.routes?.[scene.code]}
          onClick={() => {
            const routes = Object.fromEntries(
              Object.entries(policy.routes ?? {}).filter(([key]) => key !== scene.code),
            );
            update({ ...policy, routes });
          }}
        >
          重置整个场景（含模型和评测）
        </Button>
      </div>
    </div>
  );
  return (
    <div className="@container space-y-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold wrap-anywhere">{scene.name}</span>
        <Badge>{scene.code}</Badge>
        <StatusBadge tone={scene.integration === "pilot" ? "success" : "neutral"}>
          {status[scene.integration]}
        </StatusBadge>
        {scene.vision && "视觉场景仅支持 Flash"}
      </div>
      {scene.integration !== "pilot" && (
        <p className="text-sm text-secondary">该场景暂时不会发起真实调用。</p>
      )}
      <section
        aria-label="模型调用统计"
        className="divide-y divide-border rounded-lg border border-border bg-surface-muted/40 text-xs tabular-nums text-secondary"
      >
        {spend.map((item) => (
          <div key={item.model + "/" + item.currency} className="space-y-2 px-3 py-2.5">
            <div className="grid grid-cols-2 items-baseline gap-x-2 gap-y-1.5 @md:grid-cols-[1fr_0.75fr_1.25fr_1.25fr]">
              <span className="font-mono font-semibold text-ink">{item.key}</span>
              <span className="text-right">{item.calls} 次调用</span>
              <span className="wrap-anywhere @md:text-right">
                {formatUsage(item.tokens, item.audio_seconds)}
              </span>
              <span className="text-right font-semibold wrap-anywhere text-ink">
                <span className="sr-only">费用合计</span>
                <span title={formatMoney(item.amount, item.currency, "exact")}>
                  {formatMoney(item.amount, item.currency)}
                </span>
              </span>
            </div>
            {!!item.cost_sources?.length && (
              <dl className="space-y-1 border-t border-dashed border-border pt-2">
                {item.cost_sources.map(({ source, amount }) => (
                  <div
                    key={source}
                    className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1"
                  >
                    <dt
                      className={
                        source === "manual_upper_bound" || source === "estimated"
                          ? "text-warning"
                          : undefined
                      }
                    >
                      {costSourceLabels[source]}
                    </dt>
                    <dd
                      title={formatMoney(amount, item.currency, "exact")}
                      className="ml-auto wrap-anywhere"
                    >
                      {formatMoney(amount, item.currency)}
                    </dd>
                  </div>
                ))}
              </dl>
            )}
          </div>
        ))}
      </section>
      {summary ? (
        <Tabs
          className="space-y-2"
          value={profile}
          onValueChange={(next) => setProfile(next as Profile)}
        >
          <SummaryProfileTabs />
          <p className="min-h-5 px-1 text-xs leading-5 text-secondary">{description}</p>
          <TabsContent value={profile} className="pt-1">
            {panel}
          </TabsContent>
        </Tabs>
      ) : (
        panel
      )}
    </div>
  );
}
