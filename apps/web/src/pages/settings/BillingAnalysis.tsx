import { useQuery } from "@tanstack/react-query";
import { ChartNoAxesCombined } from "lucide-react";
import { externalServicesQueryKey, loadServiceUsage } from "../../api/externalServices";
import { PanelHeading } from "../../components/PanelHeader";
import { ReadFailure } from "../../components/ReadFailure";
import { DateRangePicker } from "../../components/ui/date-range-picker";
import { InlineLoading } from "../../components/ui/skeleton";
import type { DisplayPrecision } from "../../lib/utils";
import { useTabState } from "../../stores/tabState";
import { UsageBreakdown, type Grouping } from "./BillingSummary";

export function BillingAnalysis({ precision }: { precision: DisplayPrecision }) {
  const [dates, setDates] = useTabState("services.cost.dates", { from: "", to: "" });
  const [group, setGroup] = useTabState<Grouping>("services.cost.group", "");
  // 仅使用服务端全范围汇总，记录明细等进入相应页签后再分页读取。
  const params = {
    ...(group && { group_by: group }),
    ...(dates.from && { date_from: dates.from }),
    ...(dates.to && { date_to: dates.to }),
    limit: 1,
  };
  const totals = useQuery({
    queryKey: [...externalServicesQueryKey, "analysis", params],
    queryFn: ({ signal }) => loadServiceUsage(params, signal),
    refetchInterval: 30000,
    retry: false,
  });
  return (
    <section className="surface-panel pb-4">
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2 px-4 pt-4">
        <PanelHeading icon={ChartNoAxesCombined}>费用趋势与构成</PanelHeading>
        <DateRangePicker label="统计日期（北京时间）" value={dates} onChange={setDates} />
      </div>
      <p className="px-4 pt-2 text-xs leading-5 text-secondary">
        按调用日期统计，可能与入账日期不同。{!dates.from && !dates.to && "当前为全部日期。"}
      </p>
      <UsageBreakdown
        precision={precision}
        page={totals.isSuccess && !totals.isPaused ? totals.data : undefined}
        grouping={group}
        onChange={setGroup}
      />
      {totals.isLoading && (
        <div className="px-4 pt-3">
          <InlineLoading label="读取费用构成" />
        </div>
      )}
      {(totals.isError || totals.isPaused) && (
        <div className="px-4 pt-3">
          <ReadFailure
            name="费用构成"
            retry={() => void totals.refetch()}
            retrying={totals.isFetching}
          />
        </div>
      )}
    </section>
  );
}
