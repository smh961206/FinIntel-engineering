import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { useState } from "react";
import type { ApiSchemas } from "../../api/client";
import {
  externalServicesQueryKey,
  loadServiceUsage,
  type UsageQuery,
} from "../../api/externalServices";
import { ReadFailure } from "../../components/ReadFailure";
import { Pagination } from "../../components/Pagination";
import { DateRangePicker } from "../../components/ui/date-range-picker";
import { Select } from "../../components/ui/select";
import { InlineLoading } from "../../components/ui/skeleton";
import { validDay } from "../../lib/beijingDay";
import { useCursorPagination } from "../../lib/usePagination";
import { formatUsage } from "../../lib/usage";
import { formatBeijingTime, formatMoney, type DisplayPrecision } from "../../lib/utils";
import { useTabState } from "../../stores/tabState";
import { taskTitle } from "../taskPresentation";
import { TaskReference } from "../TaskReference";
import { reservationOrigin } from "../billingNavigation";
import { BillEvidence } from "./BillEvidence";
import { usagePurposes } from "./billUsage";
import { moneyUnits } from "./moneyUnits";
import { SettingGroup } from "./SettingsUi";

type Group = ApiSchemas["ExternalUsageTotal"];
type Dates = { from: string; to: string };
const colors = ["bg-accent", "bg-success", "bg-warning", "bg-secondary", "bg-danger", "bg-muted"];
const clock = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});
const presets = ["今天", "近 7 天", "本月", "自定义"];

function range(preset: string, today: string, custom: Dates) {
  if (preset === "自定义") return custom;
  const first = new Date(today + "T00:00:00Z");
  if (preset === "近 7 天") first.setUTCDate(first.getUTCDate() - 6);
  if (preset === "本月") first.setUTCDate(1);
  return { from: first.toISOString().slice(0, 10), to: today };
}
function stageName(stage: string | null | undefined) {
  if (!stage) return "未关联任务";
  return stage === "live_segment.asr"
    ? "语音转写"
    : stage === "live_segment.correct"
      ? "文本校对"
      : taskTitle(stage);
}
function amount(row: Group, precision: DisplayPrecision) {
  return row.amount == null ? "金额待核实" : formatMoney(row.amount, row.currency, precision);
}
function shares(total: Group, rows: Group[]) {
  const positive = (s: string | null) =>
    s && /^\d+(?:\.\d{1,8})?$/.test(s) ? moneyUnits(s) : null;
  const paid = positive(total.amount);
  if (!paid || !rows.length || rows.some((row) => positive(row.amount) === null)) return;
  // 仅计算条形图宽度。金额、笔数由后台按调用登记日汇总，不累加当前页。
  const parts = rows.map((row) => positive(row.amount) ?? 0n);
  if (parts.reduce((a, b) => a + b, 0n) !== paid) return;
  return parts.map((part) => String(Number((part * 10000n) / paid) / 100) + "%");
}

function GroupDetails({
  group,
  dates,
  precision,
}: {
  group: Group;
  dates: Dates;
  precision: DisplayPrecision;
}) {
  const size = 6;
  const filters: UsageQuery = {
    state: "settled",
    date_from: dates.from,
    date_to: dates.to,
    stage: group.group_id ?? "unassigned",
    currency: group.currency,
    purpose: group.purpose,
    limit: size,
  };
  const result = useInfiniteQuery({
    queryKey: [...externalServicesQueryKey, "composition-calls", filters],
    initialPageParam: null as string | null,
    queryFn: ({ signal, pageParam }) =>
      loadServiceUsage({ ...filters, ...(pageParam && { cursor: pageParam }) }, signal),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: false,
  });
  const pager = useCursorPagination(
    "services.cost.stage.page",
    JSON.stringify(filters),
    result,
    size,
  );
  const page = result.data?.pages[pager.page];
  const mismatch = result.data?.pages.some((p) =>
    p.items.some(
      (item) =>
        item.state !== "settled" ||
        item.currency !== group.currency ||
        item.purpose !== group.purpose ||
        (item.task_stage ?? null) !== (group.group_id ?? null) ||
        clock.format(new Date(item.created_at)) < dates.from ||
        clock.format(new Date(item.created_at)) > dates.to,
    ),
  );
  if (result.isError || result.isPaused || mismatch)
    return (
      <div className="p-4">
        <ReadFailure
          name="该项费用"
          message={mismatch ? "明细范围不一致，请重新核对。" : undefined}
          retry={() => void result.refetch()}
          retrying={result.isFetching}
        />
      </div>
    );
  if (!page)
    return (
      <div className="p-4">
        <InlineLoading label="读取费用明细" />
      </div>
    );
  return (
    <div className="divide-y divide-border bg-surface-muted/50 px-4">
      {page.items.length === 0 && <p className="py-3 text-secondary">未找到这组已结算记录。</p>}
      {page.items.map((item) => (
        <details key={item.reservation_id} className="group/bill">
          <summary className="flex min-h-14 cursor-pointer list-none items-center gap-2 py-3 text-[13px] [&::-webkit-details-marker]:hidden">
            <ChevronRight
              aria-hidden
              className="size-4 shrink-0 text-secondary group-open/bill:rotate-90"
            />
            <span className="min-w-0 flex-1 wrap-anywhere">
              {[item.creator_name, item.content_title].filter(Boolean).join(" · ") || item.model_id}
              <span className="mt-1 block text-xs text-secondary">
                {formatBeijingTime(item.created_at, precision)}
              </span>
            </span>
            <strong className="max-w-[48%] wrap-anywhere tabular-nums">
              {item.actual_amount === null
                ? "金额待核实"
                : formatMoney(item.actual_amount, item.currency, precision)}
            </strong>
          </summary>
          <div className="space-y-1 pb-3 pl-6 text-xs leading-5 wrap-anywhere text-secondary">
            <p>
              {item.provider} · {item.model_id} ·{" "}
              {formatUsage(item.tokens, item.audio_seconds, precision)}
            </p>
            <p>计价版本 · {item.price_versions?.join("、") || "未记录"}</p>
            <div className="flex flex-wrap items-center justify-between gap-x-3">
              <TaskReference
                state={{
                  billingRow: reservationOrigin(item.task_id ?? undefined, item.reservation_id),
                }}
                taskId={item.task_id}
                kind={item.task_kind}
                stage={item.task_stage}
                contentTitle={item.content_title}
                creatorName={item.creator_name}
              />
              <BillEvidence item={item} />
            </div>
          </div>
        </details>
      ))}
      <Pagination {...pager.controls} flush />
    </div>
  );
}

function CompositionRows({
  data,
  dates,
  precision,
}: {
  data: ApiSchemas["ExternalServiceUsagePage"];
  dates: Dates;
  precision: DisplayPrecision;
}) {
  const [selected, setSelected] = useState("");
  if (!data.total_count) return <p className="p-4 text-secondary">这段时间没有已结算的记录。</p>;
  if (!data.totals?.length)
    return <p className="p-4 text-secondary">暂时无法核对费用构成，可查看调用明细。</p>;
  return (
    <>
      {data.totals.map((total) => {
        const key = total.currency + "-" + total.purpose;
        const groups =
          data.groups?.filter(
            (g) => g.currency === total.currency && g.purpose === total.purpose,
          ) ?? [];
        const widths = shares(total, groups);
        return (
          <div key={key} className="divide-y divide-border">
            <div className="space-y-3 p-4">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <span className="text-secondary">{usagePurposes[total.purpose]} · 已结算合计</span>
                <strong className="wrap-anywhere tabular-nums">{amount(total, precision)}</strong>
              </div>
              {widths && (
                <div className="flex h-2 overflow-hidden rounded-full bg-surface-muted" aria-hidden>
                  {widths.map((width, i) => (
                    <span
                      key={groups[i]?.group_id ?? "other"}
                      className={colors[i % colors.length]}
                      style={{ width }}
                    />
                  ))}
                </div>
              )}
            </div>
            {groups.map((group, i) => {
              const id = key + "-" + (group.group_id ?? "unassigned");
              const opened = selected === id;
              return (
                <div key={id}>
                  <button
                    type="button"
                    aria-expanded={opened}
                    className="flex min-h-14 w-full items-center gap-2 px-4 py-3 text-left hover:bg-surface-muted focus-visible:outline-accent"
                    onClick={() => setSelected(opened ? "" : id)}
                  >
                    <span
                      aria-hidden
                      className={
                        "size-2 shrink-0 rounded-sm " + (colors[i % colors.length] ?? "bg-accent")
                      }
                    />
                    <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1 wrap-anywhere">
                      {stageName(group.group_name)}
                      <span className="text-xs text-secondary">{group.settled} 笔</span>
                    </span>
                    <span className="max-w-[45%] font-medium wrap-anywhere tabular-nums">
                      {amount(group, precision)}
                    </span>
                    <ChevronRight
                      aria-hidden
                      className={"size-4 shrink-0 text-secondary " + (opened ? "rotate-90" : "")}
                    />
                  </button>
                  {opened && <GroupDetails group={group} dates={dates} precision={precision} />}
                </div>
              );
            })}
          </div>
        );
      })}
      {data.groups_truncated && (
        <p className="p-4 text-xs text-secondary">仅显示前 30 组，合计涵盖全部匹配记录。</p>
      )}
    </>
  );
}

export function CostComposition({
  precision,
  asOf,
}: {
  precision: DisplayPrecision;
  asOf: string | undefined;
}) {
  const today = clock.format(asOf ? new Date(asOf) : new Date());
  const [preset, setPreset] = useTabState("services.cost.period", "今天");
  const [custom, setCustom] = useTabState("services.cost.custom", { from: today, to: today });
  const dates = range(preset, today, custom);
  const valid = validDay(dates.from) && validDay(dates.to) && dates.from <= dates.to;
  const query: UsageQuery = {
    group_by: "stage",
    state: "settled",
    date_from: dates.from,
    date_to: dates.to,
    limit: 1,
  };
  const result = useQuery({
    queryKey: [...externalServicesQueryKey, "composition", query],
    queryFn: ({ signal }) => loadServiceUsage(query, signal),
    enabled: valid,
    retry: false,
    refetchInterval: 30_000,
  });
  return (
    <div className="space-y-2">
      <SettingGroup
        title="费用构成"
        action={
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            {preset === "自定义" && (
              <DateRangePicker
                label="费用构成日期（北京时间）"
                value={custom}
                onChange={setCustom}
              />
            )}
            <Select
              className="w-auto"
              value={preset}
              onChange={(e) => setPreset(e.target.value)}
              aria-label="费用日期范围"
            >
              {presets.map((key) => (
                <option key={key}>{key}</option>
              ))}
            </Select>
          </div>
        }
      >
        {!valid ? (
          <p className="p-4 text-danger" role="alert">
            请选完整日期，结束日期不能早于起始日期。
          </p>
        ) : result.isError || result.isPaused ? (
          <div className="p-4">
            <ReadFailure
              name="费用构成"
              retry={() => void result.refetch()}
              retrying={result.isFetching}
            />
          </div>
        ) : result.isPending ? (
          <div className="p-4">
            <InlineLoading label="读取费用构成" />
          </div>
        ) : (
          <CompositionRows
            key={JSON.stringify(dates)}
            data={result.data}
            dates={dates}
            precision={precision}
          />
        )}
      </SettingGroup>
      <p className="text-xs leading-5 text-secondary">
        按北京时间的调用日期统计，可能与入账日不同。
      </p>
    </div>
  );
}
