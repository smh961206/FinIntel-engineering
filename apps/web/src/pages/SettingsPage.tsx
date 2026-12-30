import { ArrowLeft, ChevronDown } from "lucide-react";
import { Fragment, useId, useRef, useState } from "react";
import { Link, Navigate, NavLink, useLocation, useParams } from "react-router-dom";

import { settingsSections as sections } from "../components/settingsNavigation";
import { PageHeader } from "../components/PageHeader";
import { Button } from "../components/ui/button";
import { cn } from "../lib/utils";
import { RuntimePage } from "./settings/RuntimePage";
import { PlatformPage } from "./settings/PlatformPage";
import { HealthPage } from "./settings/HealthPage";
import { StoragePage } from "./settings/StoragePage";
import { SecurityPage } from "./settings/SecurityPage";
import { BillingPage } from "./settings/BillingPage";
import { ConfigStatusPage } from "./settings/ConfigStatusPage";
import { ExternalServicesPage } from "./settings/ExternalServicesPage";

const sectionPages = {
  status: <ConfigStatusPage />,
  providers: <ExternalServicesPage />,
  runtime: <RuntimePage />,
  platforms: <PlatformPage />,
  health: <HealthPage />,
  billing: <BillingPage />,
  storage: <StoragePage />,
  security: <SecurityPage />,
};

function SettingsNavigation({ current }: { current: (typeof sections)[number] }) {
  const [expanded, setExpanded] = useState(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const listId = useId();
  const CurrentIcon = current.icon;
  return (
    <nav
      aria-label="设置分区"
      className={cn(
        "min-w-0 @2xl:sticky @2xl:top-4 @2xl:self-start",
        expanded && "@max-2xl:col-span-2",
      )}
      onKeyDown={(event) => {
        if (expanded && event.key === "Escape") {
          setExpanded(false);
          toggle.current?.focus();
        }
      }}
    >
      <Button
        ref={toggle}
        type="button"
        aria-expanded={expanded}
        aria-controls={listId}
        className="ml-auto flex min-h-11 @2xl:hidden"
        onClick={() => setExpanded(!expanded)}
      >
        <CurrentIcon aria-hidden className="size-4 shrink-0 text-accent" />
        切换分区
        <ChevronDown
          aria-hidden
          className={cn("ml-auto size-4 text-secondary", expanded && "rotate-180")}
        />
      </Button>
      <div
        id={listId}
        className={cn(
          "surface-panel app-scrollbar max-h-[58dvh] flex-col gap-1 overflow-y-auto overscroll-contain p-2 @max-2xl:mt-2 @2xl:flex @2xl:max-h-[calc(100dvh-11rem)]",
          expanded ? "flex" : "hidden",
        )}
      >
        {sections.map(({ key, title, icon: Icon, group }, index) => (
          <Fragment key={key}>
            {sections[index - 1]?.group !== group && (
              <p className="px-2.5 pt-3 pb-0.5 text-xs font-medium text-muted first:pt-1.5">
                {group}
              </p>
            )}
            <NavLink
              to={`/settings/${key}`}
              onClick={() => {
                if (expanded) toggle.current?.focus();
                setExpanded(false);
              }}
              className="flex min-h-11 @2xl:min-h-10 pointer-coarse:min-h-11 shrink-0 items-center gap-2 rounded-control px-2.5 py-2 text-sm text-secondary transition-colors hover:bg-surface-muted hover:text-ink focus-visible:outline-accent aria-[current=page]:bg-accent-soft aria-[current=page]:font-medium aria-[current=page]:text-accent"
            >
              <Icon aria-hidden className="size-4 shrink-0" />
              {title}
            </NavLink>
          </Fragment>
        ))}
      </div>
    </nav>
  );
}

export function SettingsPage() {
  const { section } = useParams();
  const current = sections.find(({ key }) => key === section);
  if (!current) return <Navigate to="/settings/status" replace />;
  return <SettingsLayout section={current} />;
}

function SettingsLayout({ section }: { section: (typeof sections)[number] }) {
  const source: unknown = useLocation().state;
  const back =
    source && typeof source === "object" && "settingsFrom" in source
      ? sections.find((x) => x.key === source.settingsFrom && x.key !== section.key)
      : undefined;
  return (
    <div className="@container min-w-0">
      <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-5 @2xl:grid-cols-[12rem_minmax(0,1fr)] @2xl:items-start">
        <div className="min-w-0 @2xl:col-span-2 @max-2xl:[&_.page-header>p]:sr-only">
          <PageHeader description={section.description} />
        </div>
        <SettingsNavigation current={section} />
        <div className="@container col-span-2 min-w-0 @2xl:col-span-1">
          {back && (
            <Link
              className="mb-3 inline-flex min-h-8 items-center gap-1 text-sm text-accent hover:underline"
              to={"/settings/" + back.key}
            >
              <ArrowLeft className="size-4" aria-hidden />
              返回{back.title}
            </Link>
          )}
          {sectionPages[section.key]}
        </div>
      </div>
    </div>
  );
}
