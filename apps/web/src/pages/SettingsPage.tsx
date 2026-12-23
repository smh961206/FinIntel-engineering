import { ChevronDown, CircleGauge, Plug, Settings, Wallet } from "lucide-react";
import { useId, useRef, useState } from "react";
import { NavLink, useParams } from "react-router-dom";

import { PageHeader } from "../components/PageHeader";
import { cn } from "../lib/utils";
import { PlaceholderPage } from "./PlaceholderPage";
import { BillingPage } from "./settings/BillingPage";
import { ConfigStatusPage } from "./settings/ConfigStatusPage";
import { ExternalServicesPage } from "./settings/ExternalServicesPage";

const sections = [
  {
    key: "status",
    title: "配置状态",
    icon: CircleGauge,
    description: "查看密钥是否齐全。配置未齐时，录制和已有内容仍可使用。",
    page: ConfigStatusPage,
  },
  {
    key: "providers",
    title: "密钥与服务",
    icon: Plug,
    description: "统一配置外部服务密钥，并查看接口、计费和运行配置。",
    page: ExternalServicesPage,
  },
  {
    key: "billing",
    title: "用量与费用",
    icon: Wallet,
    description: "查看真实服务的入账费用、估算和调用记录。",
    page: BillingPage,
  },
];

const pendingSections = new Map([
  ["platforms", "平台授权"],
  ["storage", "存储"],
  ["backup", "备份恢复"],
  ["notifications", "通知"],
  ["security", "安全"],
]);

function SettingsNavigation({ current }: { current: (typeof sections)[number] | undefined }) {
  const [expanded, setExpanded] = useState(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const listId = useId();
  const CurrentIcon = expanded ? Settings : (current?.icon ?? Settings);
  return (
    <nav
      aria-label="设置分区"
      className="surface-panel min-w-0 self-start p-1.5 @4xl:sticky @4xl:top-4 @4xl:p-2"
      onKeyDown={(event) => {
        if (expanded && event.key === "Escape") {
          setExpanded(false);
          toggle.current?.focus();
        }
      }}
    >
      <button
        ref={toggle}
        type="button"
        aria-expanded={expanded}
        aria-controls={listId}
        className="flex min-h-9 w-full items-center gap-2 rounded-md px-2.5 text-sm font-medium focus-visible:outline-accent @4xl:hidden"
        onClick={() => setExpanded(!expanded)}
      >
        <CurrentIcon aria-hidden className="size-4 shrink-0 text-accent" />
        {expanded ? "切换设置分区" : (current?.title ?? "选择设置分区")}
        <ChevronDown
          aria-hidden
          className={cn("ml-auto size-4 text-secondary", expanded && "rotate-180")}
        />
      </button>
      <div
        id={listId}
        className={cn(
          "app-scrollbar max-h-[45dvh] flex-col gap-1 overflow-y-auto overscroll-contain @4xl:flex @4xl:max-h-[calc(100dvh-12rem)]",
          expanded ? "flex" : "hidden",
        )}
      >
        {sections.map(({ key, title, icon: Icon }) => (
          <NavLink
            key={key}
            to={`/settings/${key}`}
            onClick={() => setExpanded(false)}
            className="flex min-h-10 shrink-0 items-center gap-2.5 rounded-md px-2.5 py-2 text-sm text-secondary transition-colors hover:bg-surface-muted hover:text-ink focus-visible:outline-accent aria-[current=page]:bg-accent-soft aria-[current=page]:font-medium aria-[current=page]:text-accent"
          >
            <Icon aria-hidden className="size-4 shrink-0" />
            {title}
          </NavLink>
        ))}
      </div>
    </nav>
  );
}

export function SettingsPage() {
  const { section } = useParams();
  const current = sections.find(({ key }) => key === section);
  const Section = current?.page;
  return (
    <div className="@container mx-auto max-w-6xl space-y-5">
      <PageHeader description={current?.description ?? "管理系统运行配置。"} />
      <div className="grid min-w-0 gap-4 @4xl:grid-cols-[12rem_minmax(0,1fr)] @4xl:gap-5">
        <SettingsNavigation key={section} current={current} />
        <div className="min-w-0">
          {Section ? (
            <Section />
          ) : (
            <PlaceholderPage
              module={pendingSections.get(section ?? "") ?? "系统设置"}
              description="此设置分区尚未接入。"
              detail
            />
          )}
        </div>
      </div>
    </div>
  );
}
