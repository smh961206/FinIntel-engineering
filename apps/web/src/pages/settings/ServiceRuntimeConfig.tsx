import { moneyUnits } from "./moneyUnits";
import { PanelHeading } from "../../components/PanelHeader";
import { Settings2 } from "lucide-react";
import { Pagination } from "../../components/Pagination";
import { usePagination } from "../../lib/usePagination";
import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { readinessTone, versionStatus } from "./configReadiness";
import { runtimeChanges } from "./runtimeChanges";
import { useTabState } from "../../stores/tabState";
import { useId, useState } from "react";
import {
  loadRuntimeConfig,
  publishRuntimeConfig,
  type ExternalServicesState,
  type RuntimeServiceKey,
  type RuntimeServiceState,
  type RuntimeServiceValues,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { Badge, StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Select } from "../../components/ui/select";
import { InlineLoading } from "../../components/ui/skeleton";
import { formatBeijingTime, newIdempotencyKey } from "../../lib/utils";
import { useSession } from "../../session/SessionProvider";

const configQuery = ["external-services", "runtime-config"] as const;
const priceValid = (value: string) => /^\d{1,16}(\.\d{1,8})?$/.test(value) && Number(value) > 0;
type ChatTariff = NonNullable<RuntimeServiceValues["tariff"]>;
type PriceTier = "peak" | "off_peak";
type PriceField = keyof ChatTariff["peak"];
const beijingOffsetMs = 8 * 60 * 60 * 1000;
const weekdayNames = ["", "周一", "周二", "周三", "周四", "周五", "周六", "周日"];

function beijingInput(iso: string): string {
  if (!iso) return "";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return "";
  return new Date(parsed.getTime() + beijingOffsetMs).toISOString().slice(0, 16);
}

function beijingIso(local: string): string {
  return local ? `${local}:00+08:00` : "";
}

function parseHolidays(raw: string): string[] | null {
  const items = raw
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  const unique = [...new Set(items)].sort();
  if (unique.length !== items.length) return null;
  for (const item of unique) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(item)) return null;
    const parsed = new Date(`${item}T00:00:00Z`);
    if (Number.isNaN(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== item) return null;
  }
  return unique;
}

function tariffValid(tariff: ChatTariff | null | undefined): tariff is ChatTariff {
  if (!tariff) return false;
  const effective = Date.parse(tariff.effective_from);
  if (Number.isNaN(effective) || effective > Date.now()) return false;
  if (
    tariff.peak_weekdays.length === 0 ||
    tariff.peak_weekdays.some((day) => day < 1 || day > 7) ||
    tariff.peak_weekdays.some(
      (day, index) => index > 0 && day <= (tariff.peak_weekdays[index - 1] ?? 0),
    )
  )
    return false;
  if (tariff.peak_windows.length === 0) return false;
  let previousEnd = "";
  for (const window of tariff.peak_windows) {
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(window.start)) return false;
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(window.end)) return false;
    if (window.start >= window.end || (previousEnd && window.start < previousEnd)) return false;
    previousEnd = window.end;
  }
  const prices = [tariff.peak, tariff.off_peak].flatMap((tier) => [
    tier.cache_hit_input_per_million,
    tier.cache_miss_input_per_million,
    tier.output_per_million,
  ]);
  if (!prices.every(priceValid)) return false;
  return (
    moneyUnits(tariff.off_peak.cache_hit_input_per_million) <=
      moneyUnits(tariff.peak.cache_hit_input_per_million) &&
    moneyUnits(tariff.off_peak.cache_miss_input_per_million) <=
      moneyUnits(tariff.peak.cache_miss_input_per_million) &&
    moneyUnits(tariff.off_peak.output_per_million) <= moneyUnits(tariff.peak.output_per_million) &&
    moneyUnits(tariff.peak.cache_hit_input_per_million) <=
      moneyUnits(tariff.peak.cache_miss_input_per_million) &&
    moneyUnits(tariff.off_peak.cache_hit_input_per_million) <=
      moneyUnits(tariff.off_peak.cache_miss_input_per_million)
  );
}

function PriceInput({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="grid min-w-0 gap-1.5 text-sm font-medium">
      <span>{label}</span>
      <Input
        aria-label={label}
        inputMode="decimal"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}

type Activity = ExternalServicesState["activity"] | undefined;
function RuntimeForm({
  state,
  activity,
}: {
  state: RuntimeServiceState | undefined;
  activity: Activity;
}) {
  const key = state?.key ?? "deepseek.pro";
  const revision = state?.published.revision ?? 0;
  const versions = state?.versions ?? [];
  const initial: RuntimeServiceValues = state?.published.values ?? {
    endpoint: "https://api.deepseek.com/chat/completions",
    model_id: "deepseek-v4-pro",
    price_version: "",
    input_per_million: null,
    output_per_million: null,
    rate_per_hour: null,
    preprocessing: null,
    tariff: null,
  };
  const client = useQueryClient();
  const { csrfToken, isCurrentSession } = useSession();
  const historyId = useId();
  const [draft, saveDraft] = useTabState<{
    base: number;
    values: RuntimeServiceValues;
    holidays: string;
    history: string;
  } | null>("service-runtime-draft:" + key, null);
  const base = draft?.base ?? revision;
  const values = draft?.values ?? initial;
  const holidayText = draft?.holidays ?? initial.tariff?.public_holidays.join(", ") ?? "";
  const history = draft?.history ?? "";
  const [confirm, setConfirm] = useState(false);
  const [replaceWith, setReplaceWith] = useState<RuntimeServiceState["published"] | null>(null);
  const [publishKey, setPublishKey] = useState(newIdempotencyKey);
  const historyPage = usePagination(versions, "services.runtime.history.page." + key, key, 10);
  const selectedHistory = versions.find((item) => String(item.revision) === history);
  const [published, setPublished] = useState<number | null>(null);
  const mutationKey = ["save-draft", "service-runtime-draft:" + key];
  const saving = useIsMutating({ mutationKey }) > 0;
  const status = versionStatus(revision, state?.loaded_revision ?? null);
  const mutation = useMutation({
    mutationKey,
    mutationFn: (idempotencyKey: string) =>
      publishRuntimeConfig(key, { base_revision: base, values }, csrfToken, idempotencyKey),
    onSuccess: async (version) => {
      if (!isCurrentSession()) return;
      client.setQueryData<RuntimeServiceState[]>(configQuery, (previous) => {
        if (!previous) return previous;
        const old = previous.find((s) => s.key === key);
        if (old && old.published.revision >= version.revision) return previous;
        return [
          ...previous.filter((s) => s.key !== key),
          {
            key,
            published: version,
            loaded_revision: old?.loaded_revision ?? null,
            versions: [version, ...(old?.versions ?? [])],
          },
        ];
      });
      saveDraft(null);
      setConfirm(false);
      setPublished(version.revision);
      setPublishKey(newIdempotencyKey());
      void client.invalidateQueries({ queryKey: ["system", "overview"] });
      await client.invalidateQueries({ queryKey: ["external-services"] });
    },
    onError: () => {
      setConfirm(false);
      if (isCurrentSession()) void client.invalidateQueries({ queryKey: configQuery });
    },
  });
  const asr = key === "deepseek.asr";
  const tariff = values.tariff ?? null;
  const holidays = parseHolidays(holidayText);
  const chatValid =
    tariffValid(tariff) &&
    holidays !== null &&
    priceValid(values.input_per_million ?? "") &&
    priceValid(values.output_per_million ?? "") &&
    values.input_per_million === tariff.peak.cache_miss_input_per_million &&
    values.output_per_million === tariff.peak.output_per_million;
  const valid =
    /^[^:\s]{1,128}$/.test(values.price_version) &&
    (asr ? priceValid(values.rate_per_hour ?? "") : chatValid);
  const changes = runtimeChanges(initial, values);
  const stale = base !== revision;
  const dirty = !!draft;
  const change = () => {
    setConfirm(false);
    setReplaceWith(null);
    setPublished(null);
    setPublishKey(newIdempotencyKey());
    mutation.reset();
  };
  const setValues = (next: RuntimeServiceValues, raw = holidayText) => {
    saveDraft(
      !stale && JSON.stringify(next) === JSON.stringify(initial) && parseHolidays(raw) !== null
        ? null
        : { base, values: next, holidays: raw, history },
    );
  };
  const loadHistory = (version: RuntimeServiceState["published"]) => {
    change();
    saveDraft(
      version.revision === revision
        ? null
        : {
            base: revision,
            values: version.values,
            history: String(version.revision),
            holidays: version.values.tariff?.public_holidays.join(", ") ?? "",
          },
    );
  };
  const activateTariff = () => {
    change();
    setValues({
      ...values,
      tariff: {
        effective_from: "",
        timezone: "Asia/Shanghai",
        peak_weekdays: [1, 2, 3, 4, 5],
        peak_windows: [
          { start: "09:00", end: "12:00" },
          { start: "14:00", end: "18:00" },
        ],
        public_holidays: [],
        peak: {
          cache_hit_input_per_million: "",
          cache_miss_input_per_million: values.input_per_million ?? "",
          output_per_million: values.output_per_million ?? "",
        },
        off_peak: {
          cache_hit_input_per_million: "",
          cache_miss_input_per_million: "",
          output_per_million: "",
        },
      },
    });
  };
  const updateTariff = (next: ChatTariff) => {
    change();
    setValues({ ...values, tariff: next });
  };
  const updatePrice = (tier: PriceTier, field: PriceField, value: string) => {
    if (!tariff) return;
    const next = { ...tariff, [tier]: { ...tariff[tier], [field]: value } };
    change();
    setValues({
      ...values,
      tariff: next,
      input_per_million:
        tier === "peak" && field === "cache_miss_input_per_million"
          ? value
          : values.input_per_million,
      output_per_million:
        tier === "peak" && field === "output_per_million" ? value : values.output_per_million,
    });
  };
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <PanelHeading as="h3" icon={Settings2} className="text-sm">
          运行配置
        </PanelHeading>
        <div className="flex flex-wrap items-center gap-2">
          <Badge>{revision ? "已发布 V" + String(revision) : "尚未定价"}</Badge>
          <StatusBadge tone={readinessTone(status)}>
            {status === "配置异常"
              ? "加载版本异常，请重新核对"
              : state && status === "已生效"
                ? `后台已使用 V${state.loaded_revision}`
                : state?.loaded_revision
                  ? `仍在使用 V${state.loaded_revision} · 新版本待生效`
                  : revision
                    ? "等待后台切换"
                    : "未发布"}
          </StatusBadge>
        </div>
      </div>
      <p className="mt-2 text-xs text-secondary">
        {asr ? "转写按音频时长计费。" : "高峰未命中输入价和输出价用于预留上限。"}
        {state?.load_progress && <span className="block">{state.load_progress}</span>}
        发布后后台会自动加载，历史任务和已结算费用不重算。
      </p>
      <fieldset
        disabled={saving}
        className="mt-4 grid min-w-0 gap-4 sm:grid-cols-2 [&_select]:min-w-0 [&_select]:w-full"
      >
        <label className="grid min-w-0 gap-1.5 text-sm font-medium">
          <span>模型</span>
          <Input
            aria-label="运行模型"
            value={values.model_id}
            className="bg-surface-muted text-secondary"
            readOnly
          />
        </label>
        <label className="grid min-w-0 gap-1.5 text-sm font-medium">
          <span>价格版本</span>
          <Input
            aria-label="价格版本"
            value={values.price_version}
            maxLength={128}
            onChange={(e) => {
              change();
              setValues({ ...values, price_version: e.target.value });
            }}
          />
        </label>
        {asr ? (
          <>
            <label className="grid min-w-0 gap-1.5 text-sm font-medium">
              <span>每小时价格（元）</span>
              <Input
                aria-label="每小时价格（元）"
                inputMode="decimal"
                value={values.rate_per_hour ?? ""}
                onChange={(e) => {
                  change();
                  setValues({ ...values, rate_per_hour: e.target.value });
                }}
              />
            </label>
            <label className="grid min-w-0 gap-1.5 text-sm font-medium">
              <span>音频预处理</span>
              <Select
                aria-label="音频预处理"
                value={values.preprocessing ?? "pcm16-v1"}
                onChange={(e) => {
                  change();
                  setValues({
                    ...values,
                    preprocessing: e.target.value === "gain-v1" ? "gain-v1" : "pcm16-v1",
                  });
                }}
              >
                <option value="pcm16-v1">保留原音量</option>
                <option value="gain-v1">增强偏小的声音</option>
              </Select>
            </label>
          </>
        ) : (
          <>
            {tariff ? (
              <>
                <label className="grid min-w-0 gap-1.5 text-sm font-medium">
                  <span>生效时间（北京时间）</span>
                  <Input
                    aria-label="生效时间（北京时间）"
                    type="datetime-local"
                    value={beijingInput(tariff.effective_from)}
                    onChange={(event) =>
                      updateTariff({
                        ...tariff,
                        effective_from: beijingIso(event.target.value),
                      })
                    }
                  />
                </label>
                <div className="grid gap-1.5 text-sm sm:col-span-2">
                  <p className="font-medium">高峰价（元／百万 Token）</p>
                  <div className="grid gap-3 sm:grid-cols-3">
                    <PriceInput
                      label="高峰缓存命中输入价（元）"
                      value={tariff.peak.cache_hit_input_per_million}
                      onChange={(value) =>
                        updatePrice("peak", "cache_hit_input_per_million", value)
                      }
                    />
                    <PriceInput
                      label="高峰缓存未命中输入价（元）"
                      value={tariff.peak.cache_miss_input_per_million}
                      onChange={(value) =>
                        updatePrice("peak", "cache_miss_input_per_million", value)
                      }
                    />
                    <PriceInput
                      label="高峰输出价（元）"
                      value={tariff.peak.output_per_million}
                      onChange={(value) => updatePrice("peak", "output_per_million", value)}
                    />
                  </div>
                </div>
                <div className="grid gap-1.5 text-sm sm:col-span-2">
                  <p className="font-medium">空闲价（元／百万 Token）</p>
                  <div className="grid gap-3 sm:grid-cols-3">
                    <PriceInput
                      label="空闲缓存命中输入价（元）"
                      value={tariff.off_peak.cache_hit_input_per_million}
                      onChange={(value) =>
                        updatePrice("off_peak", "cache_hit_input_per_million", value)
                      }
                    />
                    <PriceInput
                      label="空闲缓存未命中输入价（元）"
                      value={tariff.off_peak.cache_miss_input_per_million}
                      onChange={(value) =>
                        updatePrice("off_peak", "cache_miss_input_per_million", value)
                      }
                    />
                    <PriceInput
                      label="空闲输出价（元）"
                      value={tariff.off_peak.output_per_million}
                      onChange={(value) => updatePrice("off_peak", "output_per_million", value)}
                    />
                  </div>
                </div>
                <div className="grid gap-2 text-sm sm:col-span-2">
                  <p className="font-medium">
                    高峰时段（北京时间，
                    {tariff.peak_weekdays.map((day) => weekdayNames[day] ?? "").join("、")}）
                  </p>
                  {tariff.peak_windows.map((window, index) => (
                    <div
                      key={String(index)}
                      className="grid items-end gap-3 sm:grid-cols-[1fr_1fr_auto]"
                    >
                      <label className="grid min-w-0 gap-1.5 font-medium">
                        <span>时段 {index + 1} 开始</span>
                        <Input
                          aria-label={`时段 ${index + 1} 开始`}
                          type="time"
                          value={window.start}
                          onChange={(event) => {
                            const peak_windows = tariff.peak_windows.map((item, itemIndex) =>
                              itemIndex === index ? { ...item, start: event.target.value } : item,
                            );
                            updateTariff({ ...tariff, peak_windows });
                          }}
                        />
                      </label>
                      <label className="grid min-w-0 gap-1.5 font-medium">
                        <span>时段 {index + 1} 结束</span>
                        <Input
                          aria-label={`时段 ${index + 1} 结束`}
                          type="time"
                          value={window.end}
                          onChange={(event) => {
                            const peak_windows = tariff.peak_windows.map((item, itemIndex) =>
                              itemIndex === index ? { ...item, end: event.target.value } : item,
                            );
                            updateTariff({ ...tariff, peak_windows });
                          }}
                        />
                      </label>
                      <Button
                        type="button"
                        variant="ghost"
                        size="compact"
                        disabled={tariff.peak_windows.length === 1}
                        onClick={() =>
                          updateTariff({
                            ...tariff,
                            peak_windows: tariff.peak_windows.filter(
                              (_item, itemIndex) => itemIndex !== index,
                            ),
                          })
                        }
                      >
                        删除时段
                      </Button>
                    </div>
                  ))}
                  <Button
                    type="button"
                    size="compact"
                    disabled={tariff.peak_windows.length >= 12}
                    onClick={() =>
                      updateTariff({
                        ...tariff,
                        peak_windows: [...tariff.peak_windows, { start: "", end: "" }],
                      })
                    }
                  >
                    添加高峰时段
                  </Button>
                </div>
                <label className="grid min-w-0 gap-1.5 text-sm font-medium sm:col-span-2">
                  <span>法定节假日（北京时间，逗号分隔）</span>
                  <Input
                    aria-label="法定节假日（北京时间，逗号分隔）"
                    placeholder="2026-10-01, 2026-10-02"
                    value={holidayText}
                    onChange={(event) => {
                      const raw = event.target.value;
                      const parsed = parseHolidays(raw);
                      change();
                      setValues(
                        parsed
                          ? { ...values, tariff: { ...tariff, public_holidays: parsed } }
                          : values,
                        raw,
                      );
                    }}
                  />
                </label>
              </>
            ) : (
              <div className="rounded-md border border-border bg-surface-muted p-3 text-sm sm:col-span-2">
                <p className="font-medium">当前版本沿用旧版固定上限价</p>
                <p className="mt-1 text-xs text-secondary">
                  旧版不会因空闲时段或缓存命中自动降价。补全分时与缓存价目后，可发布为新版本。
                </p>
                <Button type="button" size="compact" className="mt-3" onClick={activateTariff}>
                  配置分时价目
                </Button>
              </div>
            )}
          </>
        )}
        <p className="text-xs text-secondary sm:col-span-2">
          价格版本用来区分调价记录，例如 2026-12-23。
          {asr
            ? "录音声音偏小时可尝试音量增强，原录音保持不变。"
            : "只有发送到接收完整处于同一时段且缓存用量一致时才采用对应低价；跨时段、未生效或分类缺失按高峰未命中上限标记估算。未登记的节假日按工作日处理，不会少记费用。"}
        </p>
      </fieldset>
      {dirty && !valid && (
        <p role="alert" className="mt-3 text-sm text-danger">
          {asr
            ? "请填写价格版本和大于 0 的单价。版本不能包含空格或冒号，单价最多 8 位小数。"
            : "请补全当前已生效的分时与缓存价目：输入、输出、缓存命中价须大于 0 且满足上限关系，高峰时段不得重叠，节假日须为有效且不重复的日期。"}
        </p>
      )}
      <div className="mt-4 flex flex-wrap items-end justify-between gap-3 border-t border-border pt-4">
        {versions.length > 0 && (
          <div className="grid min-w-0 max-w-full gap-1.5 text-sm font-medium [&_select]:w-full [&_select]:min-w-0 [&_select]:truncate">
            <label htmlFor={historyId}>历史运行配置</label>
            <Select
              id={historyId}
              disabled={saving}
              aria-label="历史运行配置"
              value={history}
              onChange={(e) => {
                const selected = e.target.value;
                const version = versions.find((item) => String(item.revision) === selected);
                if (!version) return;
                if (dirty) {
                  setConfirm(false);
                  setReplaceWith(version);
                } else loadHistory(version);
              }}
            >
              <option value="">载入历史参数</option>
              {selectedHistory &&
                !historyPage.items.some((item) => item.revision === selectedHistory.revision) && (
                  <option value={selectedHistory.revision}>
                    V{selectedHistory.revision} · {formatBeijingTime(selectedHistory.published_at)}
                  </option>
                )}
              {historyPage.items.map((version) => (
                <option key={version.revision} value={version.revision}>
                  V{version.revision} · {formatBeijingTime(version.published_at)}
                </option>
              ))}
            </Select>
            <Pagination {...historyPage.controls} />
          </div>
        )}
        {dirty && !confirm && (
          <div className="ml-auto flex flex-wrap justify-end gap-2">
            <Button
              disabled={saving}
              onClick={() => {
                change();
                saveDraft(null);
              }}
            >
              重置参数
            </Button>
            <Button
              variant="primary"
              disabled={!valid || !changes.length || stale || saving || !!replaceWith}
              onClick={() => setConfirm(true)}
            >
              发布运行配置
            </Button>
          </div>
        )}
      </div>
      {stale && (
        <p role="alert" className="mt-3 text-sm text-warning">
          当前已发布 V{revision}，编辑基线为 V{base}
          。已保留输入，请核对差异后重置参数或重新载入历史版本。
        </p>
      )}
      {replaceWith && (
        <div role="alert" className="mt-3 space-y-2 text-sm">
          <p>载入 V{replaceWith.revision} 会覆盖未发布的参数，当前密钥不变。</p>
          <div className="flex flex-wrap justify-end gap-2">
            <Button onClick={() => setReplaceWith(null)}>保留修改</Button>
            <Button variant="danger" onClick={() => loadHistory(replaceWith)}>
              确认载入参数
            </Button>
          </div>
        </div>
      )}
      {dirty && changes.length > 0 && (
        <div className="mt-3 rounded-lg bg-surface-muted p-3 text-xs leading-5">
          <p className="font-medium">
            未发布修改 · 对比{revision ? "已发布 V" + String(revision) : "初始参数"}
          </p>
          {changes.map((change) => (
            <p className="wrap-anywhere text-secondary" key={change.field}>
              {change.field} · {change.from} → {change.to}
            </p>
          ))}
        </div>
      )}
      {confirm && dirty && (
        <div className="mt-3 rounded-md border border-border bg-surface-muted p-3">
          <p className="text-sm">
            确认将{values.model_id}{" "}
            的参数发布为新版本？加载前保留原运行版本，现有授权和共享密钥不变。
          </p>
          <p className="mt-2 text-xs leading-5 text-secondary">
            {activity
              ? "本服务在途 " +
                String(activity.reduce((n, row) => n + row.pending, 0)) +
                " 笔，待核实 " +
                String(activity.reduce((n, row) => n + row.unknown, 0)) +
                " 笔。"
              : "本服务在途情况未核实。"}
            仅影响后续调用，现有任务和账单保留原版本。发布不会重启录制器。
          </p>
          <div className="mt-3 flex flex-wrap justify-end gap-2">
            <Button disabled={saving} onClick={() => setConfirm(false)}>
              继续编辑
            </Button>
            <Button
              variant="primary"
              loading={saving}
              disabled={stale || !valid || saving || !changes.length}
              onClick={() => mutation.mutate(publishKey)}
            >
              确认发布运行配置
            </Button>
          </div>
        </div>
      )}
      {published !== null && published === revision && (
        <p role="status" className="mt-3 text-sm text-secondary">
          {status === "配置异常"
            ? "已发布，后台加载版本异常。"
            : status === "已生效"
              ? "V" + String(published) + " 已发布并加载。"
              : "V" + String(published) + " 已发布，等待后台切换到新配置。"}
        </p>
      )}
      {mutation.error && (
        <p role="alert" className="mt-3 text-sm text-danger">
          {mutation.error.message}
        </p>
      )}
    </div>
  );
}

export function ServiceRuntimeConfig({
  serviceKey,
  activity,
}: {
  serviceKey: RuntimeServiceKey;
  activity?: Activity;
}) {
  const query = useQuery({
    queryKey: configQuery,
    queryFn: ({ signal }) => loadRuntimeConfig(signal),
  });
  if (query.isPending) return <InlineLoading label="正在读取运行配置" />;
  if (query.isError || query.isPaused)
    return (
      <ReadFailure
        name="运行配置"
        retry={() => {
          void query.refetch();
        }}
      />
    );
  const state = query.data.find((item) => item.key === serviceKey);
  if (!state && serviceKey !== "deepseek.pro")
    return (
      <p className="rounded-lg border border-border p-3 text-sm text-secondary">
        待迁移现有运行配置。
      </p>
    );
  if (state && state.published.key !== serviceKey)
    return (
      <ReadFailure
        name="运行配置"
        message="返回的服务标识与当前配置不一致。"
        retry={() => void query.refetch()}
      />
    );
  return <RuntimeForm state={state} activity={activity} />;
}
