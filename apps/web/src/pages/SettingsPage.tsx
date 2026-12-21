import { Plug, ShieldCheck, WalletCards, HardDrive, Bell, DatabaseBackup } from "lucide-react";
import { NavLink, useParams } from "react-router-dom";

import { PageHeader } from "../components/PageHeader";
import { cn } from "../lib/utils";
import { PlaceholderPage } from "./PlaceholderPage";
import { ExternalServicesPage } from "./settings/ExternalServicesPage";

const sections = [
  { key: "providers", title: "外部服务", icon: Plug, available: true },
  { key: "platforms", title: "平台授权", icon: ShieldCheck, available: false },
  { key: "budget", title: "预算", icon: WalletCards, available: false },
  { key: "storage", title: "存储", icon: HardDrive, available: false },
  { key: "backup", title: "备份恢复", icon: DatabaseBackup, available: false },
  { key: "notifications", title: "通知", icon: Bell, available: false },
  { key: "security", title: "安全", icon: ShieldCheck, available: false },
] as const;

export function SettingsPage() {
  const { section } = useParams();
  return (
    <div className="@container space-y-5">
      <PageHeader description="管理外部服务和系统运行配置" />
      <div className="grid min-w-0 gap-4 @4xl:grid-cols-[10.5rem_minmax(0,1fr)]">
        <nav aria-label="设置分区" className="surface-panel h-fit p-2">
          <div className="flex flex-wrap gap-1 @4xl:flex-col">
            {sections.map(({ key, title, icon: Icon, available }) => (
              <NavLink
                key={key}
                to={`/settings/${key}`}
                className={({ isActive }) =>
                  cn(
                    "flex min-h-9 items-center gap-2 rounded-md px-2.5 py-1.5 text-sm focus-visible:outline-accent",
                    isActive
                      ? "bg-accent-soft font-medium text-accent"
                      : "text-secondary hover:bg-surface-muted hover:text-ink",
                  )
                }
              >
                <Icon className="size-4 shrink-0" aria-hidden />
                <span className="min-w-0 flex-1">{title}</span>
                {!available && <span className="text-[10px] text-muted">未接入</span>}
              </NavLink>
            ))}
          </div>
        </nav>
        <div className="min-w-0">
          {section === "providers" ? (
            <ExternalServicesPage />
          ) : (
            <PlaceholderPage
              module={sections.find((item) => item.key === section)?.title ?? "系统设置"}
              description="此设置分区尚未接入。"
              detail
            />
          )}
        </div>
      </div>
    </div>
  );
}
