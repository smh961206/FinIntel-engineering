import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { listMonitors } from "../api/live";
import { queryKeys } from "../api/queryKeys";
import { ReadFailure } from "../components/ReadFailure";
import { DateRangePicker } from "../components/ui/date-range-picker";
import { Input } from "../components/ui/input";
import { Select } from "../components/ui/select";
import { platform } from "./creatorConfig";
import { readSessionFilter } from "./live/sessionTasks";
import { taskModels, taskBillingStates, taskPeriods, type TaskFilters } from "./taskFilters";

type FieldProps = {
  value: TaskFilters;
  pinnedPrompt?: boolean;
  onChange: (filters: TaskFilters) => void;
};

function options(labels: Record<string, string>) {
  return Object.entries(labels).map(([value, label]) => (
    <option key={value} value={value}>
      {label}
    </option>
  ));
}

function MonitorOptions({ value, onChange }: FieldProps) {
  const monitors = useQuery({
    queryKey: queryKeys.liveMonitors,
    queryFn: ({ signal }) => listMonitors(signal),
    retry: false,
  });
  const matching = monitors.isSuccess
    ? monitors.data.filter((m) => !value.platform || m.platform === value.platform)
    : [];
  const chosen = matching.find((m) => m.account_id === value.account_id);
  return (
    <div className="min-w-0 space-y-1">
      <label className="grid min-w-0 gap-1">
        直播账号
        <Select
          className="w-full truncate"
          value={value.account_id ?? ""}
          onChange={(e) => {
            const next = { ...value };
            if (e.target.value) next.account_id = e.target.value;
            else delete next.account_id;
            onChange(next);
          }}
        >
          <option value="">全部账号</option>
          {value.account_id && !chosen && (
            <option value={value.account_id}>当前账号 #{value.account_id.slice(0, 8)}</option>
          )}
          {matching.map((m) => (
            <option key={m.account_id} value={m.account_id}>
              {m.name} · {platform[m.platform]} ·{" "}
              {m.platform_nickname || "#" + m.account_id.slice(0, 8)}
            </option>
          ))}
        </Select>
      </label>
      {monitors.isPending && (
        <p role="status" className="text-xs text-secondary">
          正在读取监控账号…
        </p>
      )}
      {monitors.isError && (
        <ReadFailure
          name="监控账号"
          retrying={monitors.isFetching}
          retry={() => void monitors.refetch()}
        />
      )}
      {monitors.isSuccess && !matching.length && (
        <p className="text-xs text-secondary">暂无符合条件的监控账号</p>
      )}
      {monitors.isSuccess && value.account_id && !chosen && (
        <p role="status" className="text-xs text-warning">
          当前账号不在可选列表中，保留原条件。
        </p>
      )}
    </div>
  );
}

export function TaskFilterFields({ value, onChange, pinnedPrompt }: FieldProps) {
  const hasDate = !!(value.created_from || value.created_to);
  const custom = value.created_from !== undefined || value.created_to !== undefined;
  const [expanded, setExpanded] = useState(
    !!(value.account_id || value.model_id || value.prompt_version_id || value.glossary_version_id),
  );
  const invalidVersion =
    !!(value.prompt_version_id && !readSessionFilter(value.prompt_version_id)) ||
    !!(value.glossary_version_id && !readSessionFilter(value.glossary_version_id));
  function change(key: keyof TaskFilters, field: string) {
    onChange(
      field
        ? { ...value, [key]: field }
        : Object.fromEntries(Object.entries(value).filter(([name]) => name !== key)),
    );
  }
  return (
    <>
      <div className="grid min-w-0 gap-3 text-sm sm:grid-cols-2">
        <label className="grid min-w-0 gap-1">
          创建日期（北京时间）
          <Select
            className="w-full"
            value={custom ? "custom" : (value.period ?? "")}
            onChange={(e) => {
              const next = { ...value };
              delete next.created_from;
              delete next.created_to;
              delete next.period;
              const option = e.target.value;
              if (Object.hasOwn(taskPeriods, option)) Object.assign(next, { period: option });
              // 待选的自定义日期以空草稿表示，未选时不能应用为“不限日期”。
              if (option === "custom") next.created_from = "";
              onChange(next);
            }}
          >
            <option value="">不限日期</option>
            {options(taskPeriods)}
            <option value="custom">自定义日期</option>
          </Select>
        </label>
        {custom && (
          <div className="min-w-0 self-end">
            <DateRangePicker
              modal
              label="选择任务创建日期"
              value={{ from: value.created_from ?? "", to: value.created_to ?? "" }}
              onChange={({ from, to }) => {
                const next = { ...value };
                if (from) next.created_from = from;
                else delete next.created_from;
                if (to) next.created_to = to;
                else delete next.created_to;
                onChange(next);
              }}
            />
            {!hasDate && <span className="text-xs text-secondary">请选择日期，或改为不限日期</span>}
          </div>
        )}
        <label className="grid min-w-0 gap-1">
          费用状态
          <Select
            className="w-full"
            value={value.billing_state ?? ""}
            onChange={(e) => change("billing_state", e.target.value)}
          >
            <option value="">全部费用状态</option>
            {options(taskBillingStates)}
          </Select>
        </label>
      </div>
      <details
        open={expanded}
        onToggle={(e) => setExpanded(e.currentTarget.open)}
        className="min-w-0 text-sm"
      >
        <summary className="cursor-pointer py-1 text-accent">平台、账号、模型与版本</summary>
        {expanded && (
          <div className="mt-2 grid min-w-0 gap-3 sm:grid-cols-2">
            <label className="grid min-w-0 content-start gap-1">
              直播平台
              <Select
                className="w-full"
                value={value.platform ?? ""}
                onChange={(e) => change("platform", e.target.value)}
              >
                <option value="">全部平台</option>
                {options(platform)}
              </Select>
            </label>
            <MonitorOptions value={value} onChange={onChange} />
            <label className="grid min-w-0 gap-1 sm:col-span-2">
              运行模型
              <Select
                className="w-full"
                value={value.model_id ?? ""}
                onChange={(e) => change("model_id", e.target.value)}
              >
                <option value="">全部模型</option>
                {options(taskModels)}
              </Select>
            </label>
            {(["prompt_version_id", "glossary_version_id"] as const)
              .filter((key) => !pinnedPrompt || key !== "prompt_version_id")
              .map((key) => (
                <label key={key} className="grid min-w-0 gap-1">
                  {key === "prompt_version_id" ? "提示词版本编号" : "词库版本编号"}
                  <Input
                    autoComplete="off"
                    maxLength={37}
                    value={value[key] ?? ""}
                    placeholder="完整编号（选填）"
                    aria-invalid={!!value[key] && !readSessionFilter(value[key])}
                    onChange={(e) => change(key, e.target.value.trim())}
                  />
                </label>
              ))}
            <p className="text-xs leading-5 text-secondary sm:col-span-2">
              账号按可见监控列表选择。模型、费用状态和提示词版本同时指定时须匹配同一次运行。
            </p>
          </div>
        )}
      </details>
      {invalidVersion && (
        <p role="alert" className="text-xs text-danger">
          请填写完整的版本编号（UUID）或清空该条件。
        </p>
      )}
    </>
  );
}
