import { PanelHeading } from "../../components/PanelHeader";
import { ChevronRight, GitCompareArrows, Workflow, SlidersHorizontal } from "lucide-react";
import { ServiceSearch } from "./ServiceControls";
import { useState } from "react";
import type { ApiSchemas } from "../../api/client";
import type { ExternalServicesState, ServicePolicy } from "../../api/externalServices";
import { Pagination } from "../../components/Pagination";
import { Badge, StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Select } from "../../components/ui/select";
import {
  Dialog,
  DialogBody,
  DialogHeader,
  DialogContent,
  DialogTitle,
  DialogDescription,
  DialogFooter,
  DialogClose,
  DialogTrigger,
} from "../../components/ui/dialog";
import { usePagination } from "../../lib/usePagination";

import { invalidRoute } from "./sceneValidation";

type Route = ApiSchemas["SceneRoute"];
const status = { pilot: "受控试用", offline: "离线接入", planned: "规划中" };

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
        粘贴同一提示词与输入的两份输出。原文只在本页对照，发布时保存样本编号摘要及判定。最多 100
        组。
      </p>
      <Input
        aria-label="样本编号"
        placeholder="样本编号或历史运行 ID"
        value={sample}
        onChange={(e) => setSample(e.target.value)}
      />
      <div className="grid gap-2 sm:grid-cols-2">
        {(["Flash", "Pro"] as const).map((m) => (
          <textarea
            key={m}
            aria-label={m + " 输出"}
            placeholder={m + " 输出"}
            className="min-h-28 w-full rounded-md border border-border bg-surface p-3 text-sm placeholder:text-muted focus:border-accent/60 focus:ring-2 focus:ring-accent/15 focus:outline-none"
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

export function SceneRoutes({
  advanced = false,
  data,
  policy,
  update,
}: {
  advanced?: boolean;
  data: ExternalServicesState;
  policy: ServicePolicy;
  update: (policy: ServicePolicy) => void;
}) {
  const title = advanced ? "模型参数" : "模型分配";
  const [filter, setFilter] = useState("");
  const [query, setQuery] = useState("");
  const [code, setCode] = useState("");
  const scenes = data.scenes ?? [];
  const filtered = scenes
    .filter(
      (s) =>
        !filter || s.integration === filter || (filter === "custom" && policy.routes?.[s.code]),
    )
    .filter((s) => (s.code + " " + s.name).toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => Number(b.integration === "pilot") - Number(a.integration === "pilot"));
  const page = usePagination(
    filtered,
    advanced ? "services.parameters.page" : "services.scenes.page",
    JSON.stringify([filter, query]),
    6,
  );
  const scene = scenes.find((s) => s.code === code);
  const route = scene && (policy.routes?.[scene.code] ?? scene.defaults);
  const change = (next: Route) => update({ ...policy, routes: { ...policy.routes, [code]: next } });
  const votes = Object.values(route?.comparisons ?? {});
  const better =
    votes.filter((v) => v === "pro").length > votes.filter((v) => v === "flash").length;
  const spend = data.scene_spend ?? [];
  if (!scenes.length) return null;
  return (
    <Dialog onOpenChange={() => setCode("")}>
      <DialogTrigger asChild>
        <Button>
          {advanced ? <SlidersHorizontal aria-hidden /> : <Workflow aria-hidden />}
          {title}
        </Button>
      </DialogTrigger>
      <DialogContent variant="large">
        <DialogHeader>
          <DialogTitle icon={advanced ? SlidersHorizontal : Workflow}>
            {scene ? scene.name : title}
          </DialogTitle>
          {(!scene || !route) && (
            <div className="mt-3 grid min-w-0 gap-2 sm:flex [&_select]:min-w-0 [&_select]:w-full">
              <ServiceSearch
                label="搜索模型场景"
                placeholder="搜索场景名称或 PT 编号"
                value={query}
                onChange={setQuery}
              />
              <Select
                aria-label="场景筛选"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              >
                <option value="">全部场景</option>
                {Object.entries(status).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
                <option value="custom">已自定义</option>
              </Select>
            </div>
          )}
        </DialogHeader>
        <DialogBody key={code}>
          <DialogDescription>
            {scene
              ? "修改保留在策略草稿中，返回外部服务后统一发布。"
              : advanced
                ? "选择要调整的场景。模型和深度思考可在常用设置的“模型分配”里修改。"
                : "选择每项任务使用的模型。受控试用只处理已授权的内容，离线接入和规划中的场景可提前设置，不会调用真实模型。"}
          </DialogDescription>
          {!scene || !route ? (
            <div className="mt-4 space-y-3">
              {!advanced &&
                spend
                  .filter((x) => x.code === "asr")
                  .map((x) => (
                    <div
                      key={x.model + x.currency}
                      className="rounded-md border border-border p-3 text-sm"
                    >
                      直播转写 · ASR 专用 · {x.calls} 次 · {x.amount} {x.currency}
                    </div>
                  ))}
              <div className="divide-y divide-border overflow-hidden rounded-lg border border-border">
                {page.items.map((s) => {
                  const r = policy.routes?.[s.code] ?? s.defaults;
                  return (
                    <button
                      type="button"
                      key={s.code}
                      onClick={() => setCode(s.code)}
                      className="group flex w-full flex-wrap items-center justify-between gap-2 px-3 py-3 text-left text-sm transition-colors hover:bg-surface-muted/60 focus-visible:outline-offset-[-2px]"
                    >
                      <div className="space-y-1">
                        <div className="font-medium group-hover:text-accent">{s.name}</div>
                        <div className="text-xs text-secondary">
                          {s.code} · {status[s.integration]}
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge>
                          {r.upgrade_chars ? "Flash → Pro" : r.model === "pro" ? "Pro" : "Flash"}
                        </Badge>
                        {advanced && (
                          <span className="text-xs text-secondary">
                            {r.max_tokens} Token · {r.timeout_seconds} 秒
                          </span>
                        )}
                        {r.thinking && <Badge>深度思考</Badge>}
                        {policy.routes?.[s.code] && <Badge>已自定义</Badge>}
                        <ChevronRight aria-hidden className="size-4 text-muted" />
                      </div>
                      {!advanced &&
                        spend
                          .filter((x) => x.code === s.code)
                          .map((x) => (
                            <span
                              key={x.model + x.currency}
                              className="w-full text-xs text-secondary"
                            >
                              {x.model} · {x.calls} 次 · {x.tokens} Token · {x.amount} {x.currency}
                            </span>
                          ))}
                    </button>
                  );
                })}
                {!filtered.length && (
                  <p className="py-10 text-center text-sm text-secondary">没有匹配的场景</p>
                )}
              </div>
            </div>
          ) : (
            <div className="mt-4 space-y-4 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <Badge>{code}</Badge>
                <StatusBadge tone="neutral">{status[scene.integration]}</StatusBadge>
                {scene.vision && "视觉场景仅支持 Flash"}
              </div>
              {advanced ? (
                <p className="text-sm text-secondary">
                  当前选择 {route.model === "pro" ? "Pro" : "Flash"} · 深度思考
                  {route.thinking ? "开启" : "关闭"}。修改以下参数后随策略发布。
                </p>
              ) : (
                <p className="text-sm text-secondary">
                  {scene.vision
                    ? "该场景需要识别图片，目前只可选择 Flash。"
                    : "日常校对建议使用 Flash。复杂分析可选 Pro，需要先配置单价、获得授权并等待后台启用。"}
                  {scene.integration !== "pilot" && " 该场景暂时不会发起真实调用。"}
                </p>
              )}
              <div className="grid gap-4 rounded-lg border border-border p-4 sm:grid-cols-2 [&_label]:grid [&_label]:min-w-0 [&_label]:gap-1.5 [&_label]:font-medium [&_select]:w-full [&_select]:min-w-0">
                {!advanced && (
                  <>
                    <label>
                      默认模型
                      <Select
                        aria-label="默认模型"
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
                        {!scene.vision && <option value="pro">DeepSeek Pro</option>}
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
                  </>
                )}
                {advanced &&
                  (
                    [
                      ["max_tokens", "输出上限（Token）", 2500],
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
                        onChange={(e) => change({ ...route, [k]: Number(e.target.value) })}
                      />
                    </label>
                  ))}
              </div>
              <p className="text-xs text-secondary">
                {advanced
                  ? "输出上限控制回答长度，Token 是计量文本的单位。超时是单次请求最多等待的秒数。任务本身的限制更低时按较低值执行。"
                  : "开启深度思考可能增加等待时间和费用。"}
                {!advanced &&
                  route.upgrade_chars > 0 &&
                  " 当前已启用自动升级，切换到 Pro 会关闭自动升级。"}
              </p>
              {policy.disabled_service_keys?.includes(
                route.model === "flash" ? "deepseek.flash" : "deepseek.pro",
              ) && <p className="text-warning">当前所选模型已限制调用。</p>}
              {advanced && !scene.vision && (
                <section className="space-y-3 text-sm">
                  <p className="text-xs text-secondary">
                    先比较两份已有回答，再决定是否让长内容使用 Pro。这里不会自动请求模型。
                  </p>
                  <Comparison key={code} route={route} change={change} />
                  {route.model === "flash" && (
                    <label className="grid gap-1.5 font-medium">
                      自动升级至 Pro 的最少输入字符数
                      <Input
                        type="number"
                        min={0}
                        max={1000000}
                        disabled={!better && !route.upgrade_chars}
                        value={route.upgrade_chars}
                        onChange={(e) =>
                          change({ ...route, upgrade_chars: Number(e.target.value) })
                        }
                      />
                      <span className="text-xs text-secondary">
                        填 0 始终用 Flash。Pro 胜场更多时才能设置其他值。例如填
                        5000，提示词和输入内容合计达到 5000 个字符时直接使用 Pro。
                      </span>
                    </label>
                  )}
                </section>
              )}
              {advanced && invalidRoute(route) && (
                <p role="alert" className="text-danger">
                  输出上限为 1～2500，超时为 1～600 秒。升级阈值须为 0～1000000 的整数，启用时 Pro
                  胜场须更多。
                </p>
              )}
              {advanced && (
                <Button
                  size="compact"
                  disabled={!policy.routes?.[code]}
                  onClick={() => {
                    const routes = Object.fromEntries(
                      Object.entries(policy.routes ?? {}).filter(([key]) => key !== code),
                    );
                    update({ ...policy, routes });
                  }}
                >
                  重置整个场景（含模型和评测）
                </Button>
              )}
            </div>
          )}
        </DialogBody>
        <DialogFooter className="[&_nav]:border-0 [&_nav]:p-0">
          {!scene && <Pagination {...page.controls} />}
          {scene ? (
            <Button onClick={() => setCode("")}>返回场景列表</Button>
          ) : (
            <span className="mr-auto text-xs text-secondary">共 {filtered.length} 个场景</span>
          )}
          <DialogClose asChild>
            <Button variant="primary">完成编辑</Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
