import { Monitor, Moon, Sun } from "lucide-react";
import { useParams } from "react-router-dom";

import { PageHeader } from "../components/PageHeader";
import { Button } from "../components/ui/button";
import { cn } from "../lib/utils";
import {
  useLayoutStore,
  type DensityPreference,
  type ThemePreference,
} from "../stores/layoutStore";
import { PlaceholderPage } from "./PlaceholderPage";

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
      <PageHeader description="集中管理界面主题和信息密度" />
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
  if (section === "appearance") return <AppearanceSettings />;
  return (
    <PlaceholderPage
      module="系统设置"
      description="该设置分区尚未接入；主题和界面密度可在外观设置中调整。"
    />
  );
}
