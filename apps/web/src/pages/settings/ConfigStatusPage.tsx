import { CircleAlert, CircleCheck, KeyRound } from "lucide-react";
import { Link } from "react-router-dom";

import { PanelHeading } from "../../components/PanelHeader";
import { ReadFailure } from "../../components/ReadFailure";
import { StatusBadge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { PanelLoading } from "../../components/Loading";
import { useReadiness } from "./configReadiness";

export function ConfigStatusPage() {
  const { label, items, loading, retry, retrying } = useReadiness();
  const ready = label === "配置已生效";
  if (loading) return <PanelLoading label="读取配置状态" />;
  if (!items.length)
    return (
      <ReadFailure
        name="配置状态"
        message="配置状态未知，请重新核对。"
        retry={retry}
        retrying={retrying}
      />
    );
  return (
    <div className="space-y-4">
      <section className="surface-panel px-4 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <PanelHeading icon={ready ? CircleCheck : CircleAlert}>配置状态</PanelHeading>
          <StatusBadge tone={ready ? "success" : "warning"}>{label}</StatusBadge>
        </div>
        <p className="mt-2 text-sm text-secondary">
          录制和已有内容仍可使用。
          {items.some((item) => item.status === "未配置") &&
            "缺少密钥的直播转写、分析和财经查询会等待配置。"}
          已保存只表示凭据已登记，实际调用仍需授权和预算。
        </p>
      </section>
      <section className="surface-panel divide-y divide-border">
        {items.map((item) => (
          <div
            key={item.title}
            className="flex flex-wrap items-center justify-between gap-3 px-4 py-4"
          >
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-sm font-medium">{item.title}</h3>
                <StatusBadge tone={item.status === "已生效" ? "success" : "warning"}>
                  {item.status}
                </StatusBadge>
              </div>
              <p className="mt-1 text-xs text-secondary">{item.detail}</p>
            </div>
            <Button
              asChild
              size="compact"
              variant={item.status === "已生效" ? "secondary" : "primary"}
            >
              <Link to="/settings/providers">
                <KeyRound aria-hidden />
                {item.status === "未配置" ? "前往配置" : "查看配置"}
              </Link>
            </Button>
          </div>
        ))}
      </section>
    </div>
  );
}
