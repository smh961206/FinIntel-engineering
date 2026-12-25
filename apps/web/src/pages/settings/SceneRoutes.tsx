import { Textarea } from "../../components/ui/textarea";
import { formatUsage } from "../../lib/usage";
import { formatMoney } from "../../lib/utils";
import { PanelHeading } from "../../components/PanelHeader";
import {
  BookOpen,
  FileText,
  GitCompareArrows,
  GitMerge,
  LayoutList,
  SlidersHorizontal,
} from "lucide-react";
import { useId, useState } from "react";
import type { ApiSchemas } from "../../api/client";
import type { ExternalServicesState, ServicePolicy } from "../../api/externalServices";
import { Badge, StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Select } from "../../components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../../components/ui/tabs";
import { editorRoute, MAX_ROUTE_OUTPUT_TOKENS, routeErrors, spendByModel } from "./sceneValidation";

type Route = ApiSchemas["SceneRoute"];
type Scene = ApiSchemas["ModelScene"];
const status = { pilot: "已接入", offline: "离线接入", planned: "规划中" };
const profiles = [
  ["chapter_page", "分章分页", FileText, "按原文分页整理分章，完整保留每个锚点"],
  ["chapter_merge", "中间归并", GitMerge, "摘要过多时合并层级，供概览使用"],
  ["overview", "概览", LayoutList, "一次生成综述与补充，分别展示"],
  ["detail", "详述", BookOpen, "按主题展开，保留完整原文依据"],
] as const;
type Profile = keyof ApiSchemas["SummaryProfiles"];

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
    <div className="space-y-3 rounded-lg border border-border p-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <PanelHeading as="h3" icon={GitCompareArrows}>
          人工对照评测
        </PanelHeading>
        <span className="text-xs text-secondary">
          Flash 胜 {count("flash")} · 平局 {count("tie")} · Pro 胜 {count("pro")}
        </span>
      </div>
      <p className="text-xs text-secondary">
        粘贴同一提示词与输入的两份输出。原文只在本页对照，仅保存样本编号摘要及判定。最多 100 组。
      </p>
      <Input
        aria-label="样本编号"
        placeholder="样本编号或历史运行 ID"
        value={sample}
        onChange={(e) => setSample(e.target.value)}
      />
      <div className="grid gap-2 sm:grid-cols-2">
        {(["Flash", "Pro"] as const).map((m) => (
          <Textarea
            key={m}
            aria-label={m + " 输出"}
            placeholder={m + " 输出"}
            className="min-h-28"
            value={m === "Flash" ? flash : pro}
            onChange={(e) => (m === "Flash" ? setFlash : setPro)(e.target.value)}
          />
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        {(["flash", "tie", "pro"] as const).map((v) => (
          <Button
            key={v}
            disabled={busy || !sample.trim() || !flash.trim() || !pro.trim() || votes.length >= 100}
            onClick={() => void record(v)}
          >
            {v === "tie" ? "平局" : v === "flash" ? "Flash 更好" : "Pro 更好"}
          </Button>
        ))}
        {votes.length > 0 && (
          <Button
            variant="danger"
            disabled={busy}
            onClick={() => change({ ...route, comparisons: {}, upgrade_chars: 0 })}
          >
            清空评测
          </Button>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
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
  const [profile, setProfile] = useState<Profile>("chapter_page");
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
  const description = profiles.find(([key]) => key === profile)?.[3];
  const panel = (
    <div className="space-y-4">
      <div className="grid gap-4 rounded-lg border border-border bg-surface-muted/30 p-4 sm:grid-cols-2 [&_label]:grid [&_label]:min-w-0 [&_label]:gap-1.5 [&_label]:font-medium [&_select]:w-full [&_select]:min-w-0">
        <label>
          默认模型
          <Select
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
            aria-label="深度思考"
            value={String(route.thinking)}
            onChange={(e) => change({ ...route, thinking: e.target.value === "true" })}
          >
            <option value="false">关闭</option>
            <option value="true">开启</option>
          </Select>
        </label>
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
      <p className="text-xs text-secondary">
        开启深度思考可能增加等待时间和费用。
        {route.upgrade_chars > 0 && " 当前已启用自动升级，切换到 Pro 会关闭自动升级。"}
      </p>
      <section className="rounded-lg border border-border bg-surface px-4">
        <div className="border-b border-border py-3 font-medium">
          <PanelHeading icon={SlidersHorizontal} as="span" className="inline-flex align-middle">
            参数与评测
          </PanelHeading>
        </div>
        <div className="space-y-3 pt-4 pb-4">
          <div className="grid gap-4 sm:grid-cols-2 [&_label]:grid [&_label]:min-w-0 [&_label]:gap-1.5 [&_label]:font-medium">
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
          <p className="text-xs text-secondary">
            超时是单次请求最多等待的秒数。任务本身的限制更低时按较低值执行。
          </p>
          {!scene.vision && (
            <section className="space-y-3 text-sm">
              <p className="text-xs text-secondary">
                先比较两份已有回答，再决定是否让长内容使用 Pro。这里不会自动请求模型。
              </p>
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
                    填 0 始终用 Flash。Pro 胜场更多时才能设置其他值。例如填
                    5000，提示词和输入内容合计达到 5000 个字符时直接使用 Pro。
                  </span>
                </label>
              )}
            </section>
          )}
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
      </section>
    </div>
  );
  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge>{scene.code}</Badge>
        <StatusBadge tone="neutral">{status[scene.integration]}</StatusBadge>
        {scene.vision && "视觉场景仅支持 Flash"}
      </div>
      {scene.integration !== "pilot" && (
        <p className="text-sm text-secondary">该场景暂时不会发起真实调用。</p>
      )}
      <section aria-label="模型调用统计" className="grid gap-2 sm:grid-cols-2">
        {spend.map((item) => (
          <div
            key={item.key}
            className="rounded-lg border border-border bg-surface-muted/30 px-3 py-2.5"
          >
            <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
              <span className="font-mono text-xs font-semibold text-ink">{item.key}</span>
              <span className="text-xs tabular-nums text-secondary">{item.calls} 次调用</span>
            </div>
            <div className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-secondary">
              <span>
                费用{" "}
                <span className="font-medium tabular-nums text-ink">
                  {formatMoney(item.amount, item.currency)}
                </span>
              </span>
              <span className="tabular-nums">
                用量 {formatUsage(item.tokens, item.audio_seconds)}
              </span>
            </div>
          </div>
        ))}
      </section>
      {summary ? (
        <Tabs value={profile} onValueChange={(next) => setProfile(next as Profile)}>
          <TabsList aria-label="请求画像" className="grid grid-cols-4">
            {profiles.map(([key, label, Icon]) => (
              <TabsTrigger key={key} value={key} className="px-1 text-xs sm:px-2.5 sm:text-sm">
                <Icon aria-hidden className="hidden size-3.5 shrink-0 sm:block" />
                <span className="truncate">{label}</span>
              </TabsTrigger>
            ))}
          </TabsList>
          <p className="min-h-5 px-1 text-xs leading-5 text-secondary">{description}</p>
          <TabsContent value={profile} className="space-y-4">
            {panel}
          </TabsContent>
        </Tabs>
      ) : (
        panel
      )}
    </div>
  );
}
