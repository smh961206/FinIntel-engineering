import { Disclosure } from "./SettingsUi";
import type { ApiSchemas } from "../../api/client";
import { formatBeijingTime } from "../../lib/utils";

const operationLabels = {
  "system.runtime_published": "修改运行设置",
  "external_services.policy_published": "发布调用策略",
  "external_services.policy_rolled_back": "回退调用策略",
  "external_services.runtime_published": "发布运行配置",
  "external_services.deepseek_credential_published": "更新 DeepSeek 共享密钥",
  "external_services.financial_credential_published": "更新财经数据凭据",
  "glossary.published": "发布词库",
  "glossary.rolled_back": "回退词库",
};

export function RecentChanges({
  changes,
  title = "最近变更",
}: {
  changes: ApiSchemas["ConfigurationChange"][];
  title?: string;
}) {
  return (
    <Disclosure
      title={title}
      aside={changes[0] ? formatBeijingTime(changes[0].created_at) : "暂无记录"}
    >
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
          仅展示最近 8 条运行设置、服务、密钥和词库变更。密钥内容不会显示。
        </p>
      </div>
    </Disclosure>
  );
}
