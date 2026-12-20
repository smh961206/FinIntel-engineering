import {
  Monitor,
  Moon,
  Sun,
  Plug,
  ShieldCheck,
  WalletCards,
  HardDrive,
  Bell,
  DatabaseBackup,
} from "lucide-react";
import { NavLink, useParams } from "react-router-dom";

import { PageHeader } from "../components/PageHeader";
import { Button } from "../components/ui/button";
import { cn } from "../lib/utils";
import {
  useLayoutStore,
  type DensityPreference,
  type ThemePreference,
} from "../stores/layoutStore";
import { PlaceholderPage } from "./PlaceholderPage";
import { ExternalServicesPage } from "./settings/ExternalServicesPage";

const sections = [
  { key: "appearance", title: "外观", icon: Monitor, available: true },
  { key: "providers", title: "外部服务", icon: Plug, available: true },
  { key: "platforms", title: "平台授权", icon: ShieldCheck, available: false },
  { key: "budget", title: "预算", icon: WalletCards, available: false },
  { key: "storage", title: "存储", icon: HardDrive, available: false },
  { key: "backup", title: "备份恢复", icon: DatabaseBackup, available: false },
  { key: "notifications", title: "通知", icon: Bell, available: false },
  { key: "security", title: "安全", icon: ShieldCheck, available: false },
] as const;

const themes: readonly { value: ThemePreference; label: string; icon: typeof Sun }[] = [
  { value: "light", label: "浅色", icon: Sun },
  { value: "dark", label: "深色", icon: Moon },
  { value: "system", label: "跟随系统", icon: Monitor },
];

const densities: readonly { value: DensityPreference; label: string; detail: string }[] = [
  { value: "comfortable", label: "舒适", detail: "默认字号与间距" },
  { value: "compact", label: "紧凑", detail: "同屏展示更多内容" },
];

function OptionButton({
  selected,
  onClick,
  children,
}: {
  selected: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <Button
      type="button"
      variant="secondary"
      aria-pressed={selected}
      className={cn(
        "h-auto min-h-10 justify-start px-3 py-2",
        selected && "border-accent/45 bg-accent-soft text-accent hover:bg-accent-soft",
      )}
      onClick={onClick}
    >
      {children}
    </Button>
  );
}

function AppearanceSettings() {
  const theme = useLayoutStore((state) => state.theme);
  const density = useLayoutStore((state) => state.density);
  const setTheme = useLayoutStore((state) => state.setTheme);
  const setDensity = useLayoutStore((state) => state.setDensity);

  return (
    <div className="@container space-y-5" data-testid="settings-appearance">
      <section aria-label="外观设置" className="surface-panel overflow-hidden">
        <div className="border-b border-border px-4 py-3 sm:px-5">
          <h2 className="font-semibold">显示偏好</h2>
          <p className="mt-0.5 text-xs text-muted">
            设置保存在当前浏览器，刷新和重新打开页面后继续生效。
          </p>
        </div>
        <div className="divide-y divide-border">
          <div className="grid gap-3 px-4 py-4 sm:grid-cols-[minmax(10rem,0.7fr)_minmax(0,1.5fr)] sm:items-center sm:px-5">
            <div>
              <h3 className="text-sm font-medium">主题</h3>
              <p className="text-xs text-secondary">跟随系统会随操作系统深浅色自动切换。</p>
            </div>
            <div role="group" aria-label="界面主题" className="flex flex-wrap gap-2">
              {themes.map(({ value, label, icon: Icon }) => (
                <OptionButton
                  key={value}
                  selected={theme === value}
                  onClick={() => setTheme(value)}
                >
                  <Icon aria-hidden />
                  {label}
                </OptionButton>
              ))}
            </div>
          </div>
          <div className="grid gap-3 px-4 py-4 sm:grid-cols-[minmax(10rem,0.7fr)_minmax(0,1.5fr)] sm:items-center sm:px-5">
            <div>
              <h3 className="text-sm font-medium">界面密度</h3>
              <p className="text-xs text-secondary">紧凑模式缩小字号与间距，适合信息密集场景。</p>
            </div>
            <div role="group" aria-label="界面密度" className="flex flex-wrap gap-2">
              {densities.map((item) => (
                <OptionButton
                  key={item.value}
                  selected={density === item.value}
                  onClick={() => setDensity(item.value)}
                >
                  <span className="grid gap-0.5 text-left">
                    <span>{item.label}</span>
                    <span className="text-[11px] font-normal text-muted">{item.detail}</span>
                  </span>
                </OptionButton>
              ))}
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}

export function SettingsPage() {
  const { section } = useParams();
  return (
    <div className="@container space-y-5">
      <PageHeader description="管理应用外观、外部服务和系统运行配置" />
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
          {section === "appearance" ? (
            <AppearanceSettings />
          ) : section === "providers" ? (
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
