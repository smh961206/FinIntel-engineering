import { ChevronDown } from "lucide-react";
import type { ApiSchemas } from "../../api/client";
import { formatBeijingTime } from "../../lib/utils";

const operationLabels = {
  "external_services.policy_published": "发布调用策略",
  "external_services.policy_rolled_back": "回退调用策略",
  "external_services.runtime_published": "发布运行配置",
  "external_services.deepseek_credential_published": "更新 DeepSeek 共享密钥",
  "external_services.financial_credential_published": "更新财经数据凭据",
  "glossary.published": "发布词库",
  "glossary.rolled_back": "回退词库",
};

export function RecentChanges({ changes }: { changes: ApiSchemas["ConfigurationChange"][] }) {
  return (
    <details className="group surface-panel text-sm">
      <summary className="flex min-h-11 cursor-pointer flex-wrap items-center gap-2 px-4 py-3 font-medium">
        最近配置变更
        <span className="min-w-0 flex-1 truncate text-right text-xs font-normal text-secondary">
          {changes[0] ? operationLabels[changes[0].operation] : "暂无记录"}
        </span>
        <ChevronDown aria-hidden className="size-4 text-muted group-open:rotate-180" />
      </summary>
      <div className="divide-y divide-border border-t border-border px-4 text-xs text-secondary">
        {changes.map((row, i) => (
          <div
            key={row.created_at + String(i)}
            className="flex flex-wrap justify-between gap-2 py-3"
          >
            <span>{operationLabels[row.operation]}</span>
            <time className="tabular-nums">{formatBeijingTime(row.created_at, "exact")}</time>
          </div>
        ))}
        <p className="py-3 text-muted">
          仅展示最近 8 条服务配置、密钥和词库变更。密钥内容不会显示。
        </p>
      </div>
    </details>
  );
}
