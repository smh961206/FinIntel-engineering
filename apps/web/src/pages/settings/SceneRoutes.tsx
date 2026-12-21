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
    <div className="space-y-3 rounded-lg border border-border p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong>人工对照评测</strong>
        <span>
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
            className="min-h-28 w-full rounded-md border border-border bg-transparent p-2"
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
  data,
  policy,
  update,
}: {
  data: ExternalServicesState;
  policy: ServicePolicy;
  update: (policy: ServicePolicy) => void;
}) {
  const [query, setQuery] = useState("");
  const [code, setCode] = useState("");
  const scenes = data.scenes ?? [];
  const filtered = scenes
    .filter((s) => (s.code + " " + s.name).toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => Number(b.integration === "pilot") - Number(a.integration === "pilot"));
  const page = usePagination(filtered, "services.scenes.page", query, 6);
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
        <Button>模型分配</Button>
      </DialogTrigger>
      <DialogContent variant="large">
        <DialogHeader>
          <DialogTitle>{scene ? scene.name : "模型分配"}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <DialogDescription>
            与提示词工程共用场景编号。仅受控试用场景可按已有授权调用。费用为历史已入账金额，含真实评测。
          </DialogDescription>
          {!scene || !route ? (
            <div className="mt-4 space-y-3">
              {spend
                .filter((x) => x.code === "asr")
                .map((x) => (
                  <div
                    key={x.model + x.currency}
                    className="rounded-md border border-border p-3 text-sm"
                  >
                    直播转写 · ASR 专用 · {x.calls} 次 · {x.amount} {x.currency}
                  </div>
                ))}
              <Input
                aria-label="搜索模型场景"
                placeholder="搜索场景名称或 PT 编号"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <div className="divide-y divide-border">
                {page.items.map((s) => {
                  const r = policy.routes?.[s.code] ?? s.defaults;
                  return (
                    <button
                      type="button"
                      key={s.code}
                      onClick={() => setCode(s.code)}
                      className="flex w-full flex-wrap items-center justify-between gap-2 py-3 text-left text-sm hover:bg-accent/5"
                    >
                      <div className="space-y-1">
                        <div className="font-medium">{s.name}</div>
                        <div className="text-xs text-secondary">
                          {s.code} · {status[s.integration]}
                        </div>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <Badge>
                          {r.upgrade_chars ? "Flash → Pro" : r.model === "pro" ? "Pro" : "Flash"}
                        </Badge>
                        {r.thinking && <Badge>深度思考</Badge>}
                        {policy.routes?.[s.code] && <Badge>已自定义</Badge>}
                      </div>
                      {spend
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
              </div>
              {!filtered.length && <p>没有匹配的场景</p>}
              <Pagination {...page.controls} />
            </div>
          ) : (
            <div className="mt-4 space-y-4 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <Badge>{code}</Badge>
                <StatusBadge tone="neutral">{status[scene.integration]}</StatusBadge>
                {scene.vision && "视觉场景仅支持 Flash"}
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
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
                {(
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
                      value={route[k]}
                      onChange={(e) => change({ ...route, [k]: Number(e.target.value) })}
                    />
                  </label>
                ))}
              </div>
              <p className="text-xs text-secondary">
                任务上限仍然有效。提示词真实评测可单独指定模型。Pro 需独立定价、部署授权和 Worker
                加载，未满足时会阻止调用。
              </p>
              {policy.disabled_service_keys?.includes(
                route.model === "flash" ? "deepseek.flash" : "deepseek.pro",
              ) && <p className="text-warning">当前所选模型已限制调用。</p>}
              {!scene.vision && (
                <>
                  <Comparison key={code} route={route} change={change} />
                  {route.model === "flash" && (
                    <label className="block">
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
                        0 表示固定模型。Pro
                        胜场更多时可设置阈值，按编译后提示词长度判断，失败不重试其他模型。
                      </span>
                    </label>
                  )}
                </>
              )}
              {invalidRoute(route) && (
                <p role="alert" className="text-danger">
                  输出上限为 1～2500，超时为 1～600 秒。升级阈值须为 0～1000000 的整数，启用时 Pro
                  胜场须更多。
                </p>
              )}
              <Button
                onClick={() => {
                  const routes = Object.fromEntries(
                    Object.entries(policy.routes ?? {}).filter(([key]) => key !== code),
                  );
                  update({ ...policy, routes });
                }}
              >
                恢复场景默认值
              </Button>
            </div>
          )}
        </DialogBody>
        <DialogFooter>
          {scene && <Button onClick={() => setCode("")}>返回场景列表</Button>}
          <DialogClose asChild>
            <Button variant="primary">完成编辑</Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
