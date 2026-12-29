import { BellRing } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import type { ExternalServicesState } from "../../api/externalServices";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Switch } from "../../components/ui/switch-track";
import { useLayoutStore } from "../../stores/layoutStore";
import { moneyUnits } from "./moneyUnits";
import { SectionTitle } from "./SettingsUi";

const settingKey = "services.billing.alerts";
const periods = { day: "今日", month: "本月" } as const;
type Lines = Record<string, string>;
const valid = (value: string) => /^\d{1,16}(?:\.\d{1,8})?$/.test(value) && moneyUnits(value) > 0n;

// 仅保留本浏览器的提醒偏好，永不缓存消费金额、调用记录或供应商信息。
function useLines(): Lines {
  const raw = useLayoutStore((state) => state.viewStates["/settings"]?.values[settingKey]);
  if (!raw) return {};
  try {
    const stored: unknown = JSON.parse(raw);
    if (!stored || typeof stored !== "object") return {};
    const lines: Lines = {};
    for (const [key, value] of Object.entries(stored)) {
      if (key === "unknown" && value === "on") lines.unknown = "on";
      if (/^(day|month)\.[A-Z]{3}$/.test(key) && typeof value === "string" && valid(value))
        lines[key] = value;
    }
    return lines;
  } catch {
    return {};
  }
}

function warnings(data: ExternalServicesState | undefined, lines: Lines) {
  if (!data?.as_of || !data.settlements) return [];
  const reached = data.settlements
    .filter(({ currency, amount, period }) => {
      const line = lines[period + "." + currency];
      return !!line && /^\d+(?:\.\d{1,8})?$/.test(amount) && moneyUnits(amount) >= moneyUnits(line);
    })
    .map(({ period, currency }) => periods[period] + " " + currency + " 已达到提醒线");
  if (lines.unknown && data.unknown_calls)
    reached.push("有 " + String(data.unknown_calls) + " 笔待对账");
  return reached;
}

export function BillingAlertLink({ data }: { data: ExternalServicesState | undefined }) {
  const alerts = warnings(data, useLines());
  if (!alerts.length) return null;
  const label = "费用提醒 · " + alerts.join("，");
  return (
    <Link
      to="/settings/billing"
      aria-label={label}
      title={label}
      className="inline-flex min-h-8 shrink-0 items-center gap-1 rounded px-1.5 text-warning hover:bg-surface-muted focus-visible:outline-accent"
    >
      <BellRing aria-hidden className="size-4" />
      <span className="hidden sm:inline">费用提醒</span>
      <span role="status" className="sr-only">
        {label}
      </span>
    </Link>
  );
}

export function BillingAlerts({ data, fresh }: { data: ExternalServicesState; fresh: boolean }) {
  const current = useLines();
  const [draft, setDraft] = useState<Lines | null>(null);
  const [saved, setSaved] = useState(false);
  const [open, setOpen] = useState(false);
  const save = useLayoutStore((state) => state.setTabValue);
  const lines = draft ?? current;
  const alerts = warnings(fresh ? data : undefined, current);
  const currencies = new Set([
    data.budget.currency,
    ...(data.settlements ?? []).map((row) => row.currency),
    ...Object.keys(lines)
      .filter((key) => key !== "unknown")
      .map((key) => key.slice(-3)),
  ]);
  function update(key: string, value: string) {
    setSaved(false);
    setDraft({ ...lines, [key]: value });
  }
  const invalid = Object.entries(lines).some(
    ([key, value]) => !!value && key !== "unknown" && !valid(value),
  );
  return (
    <>
      <SectionTitle title="用量与费用">
        <Button
          variant="secondary"
          size="compact"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          <BellRing aria-hidden />
          {open ? "收起提醒" : "费用提醒"}
          {draft ? " · 未应用" : ""}
        </Button>
      </SectionTitle>
      {alerts.length > 0 && (
        <p role="status" className="pt-2 font-medium text-warning">
          {alerts.join("，")}
        </p>
      )}
      {saved && (
        <p role="status" className="text-sm text-success">
          已应用到本浏览器
        </p>
      )}
      {open && (
        <form
          aria-label="费用提醒"
          className="surface-panel space-y-3 p-4 text-[13px] leading-5 text-secondary"
          onSubmit={(event) => {
            event.preventDefault();
            if (invalid || !draft) return;
            const values = Object.fromEntries(Object.entries(draft).filter(([, value]) => value));
            save("/settings", settingKey, JSON.stringify(values));
            setDraft(null);
            setSaved(true);
            setOpen(false);
          }}
        >
          <p>
            登录并打开本机网页时，按已结算金额（含估算）在底栏提示。留空关闭。不会暂停处理、自动重试或发送外部通知。
          </p>
          {!fresh && <p className="text-warning">账单更新中断，提醒待重新核对。</p>}
          {[...currencies].map((currency) => (
            <div key={currency} className="grid gap-3 @md:grid-cols-2">
              {(["day", "month"] as const).map((period) => {
                const key = period + "." + currency;
                const value = lines[key] ?? "";
                return (
                  <label key={key} className="grid gap-1">
                    {periods[period]}提醒线（{currency}）
                    <Input
                      value={value}
                      inputMode="decimal"
                      placeholder="未设置"
                      maxLength={25}
                      aria-invalid={!!value && !valid(value)}
                      onChange={(event) => update(key, event.target.value)}
                    />
                  </label>
                );
              })}
            </div>
          ))}
          {invalid && (
            <p role="alert" className="text-danger">
              请输入正数，整数最多 16 位，小数最多 8 位。
            </p>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Switch
              label="有待对账时提醒"
              checked={lines.unknown === "on"}
              onChange={(on) => update("unknown", on ? "on" : "")}
            >
              有待对账时提醒
            </Switch>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="ghost"
                size="compact"
                onClick={() => {
                  setDraft(null);
                  setOpen(false);
                }}
              >
                取消
              </Button>
              <Button type="submit" disabled={!draft || invalid} size="compact">
                保存提醒
              </Button>
            </div>
          </div>
        </form>
      )}
    </>
  );
}
