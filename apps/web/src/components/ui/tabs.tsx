import * as React from "react";

import { cn } from "../../lib/utils";

type TabsContextValue = {
  value: string;
  onValueChange: (value: string) => void;
  baseId: string;
};

const TabsContext = React.createContext<TabsContextValue | null>(null);

function useTabsContext() {
  const context = React.useContext(TabsContext);
  if (!context) throw new Error("Tabs components must be used inside <Tabs>");
  return context;
}

export function Tabs({
  value,
  onValueChange,
  className,
  ...props
}: Omit<React.ComponentProps<"div">, "onChange"> & {
  value: string;
  onValueChange: (value: string) => void;
}) {
  const baseId = React.useId();
  return (
    <TabsContext.Provider value={{ value, onValueChange, baseId }}>
      <div className={cn("space-y-3", className)} {...props} />
    </TabsContext.Provider>
  );
}

export function TabsList({ className, onKeyDown, ...props }: React.ComponentProps<"div">) {
  const { value, onValueChange } = useTabsContext();
  return (
    <div
      role="tablist"
      className={cn(
        "inline-flex w-full items-center justify-center gap-1 rounded-lg bg-surface-muted p-1 text-secondary",
        className,
      )}
      onKeyDown={(event) => {
        onKeyDown?.(event);
        if (event.defaultPrevented) return;
        const tabs = Array.from(
          event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]:not([disabled])'),
        );
        const current = tabs.findIndex((tab) => tab.dataset.value === value);
        if (current < 0) return;
        const nextIndex =
          event.key === "ArrowRight"
            ? (current + 1) % tabs.length
            : event.key === "ArrowLeft"
              ? (current + tabs.length - 1) % tabs.length
              : event.key === "Home"
                ? 0
                : event.key === "End"
                  ? tabs.length - 1
                  : null;
        if (nextIndex === null) return;
        event.preventDefault();
        const next = tabs[nextIndex];
        const nextValue = next?.dataset.value;
        if (!next || !nextValue) return;
        onValueChange(nextValue);
        next.focus();
      }}
      {...props}
    />
  );
}

export function TabsTrigger({
  value,
  className,
  ...props
}: Omit<React.ComponentProps<"button">, "value"> & { value: string }) {
  const context = useTabsContext();
  const active = context.value === value;
  return (
    <button
      type="button"
      role="tab"
      id={`${context.baseId}-tab-${value}`}
      aria-controls={`${context.baseId}-panel-${value}`}
      aria-selected={active}
      data-state={active ? "active" : "inactive"}
      data-value={value}
      tabIndex={active ? 0 : -1}
      className={cn(
        "inline-flex min-w-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-md px-2.5 py-1.5 text-sm font-medium text-secondary transition-[background-color,color,box-shadow] duration-150 ease-out hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/30 disabled:pointer-events-none disabled:opacity-50 data-[state=active]:bg-surface data-[state=active]:text-accent data-[state=active]:shadow-sm",
        className,
      )}
      onClick={() => context.onValueChange(value)}
      {...props}
    />
  );
}

export function TabsContent({
  value,
  className,
  forceMount = false,
  ...props
}: React.ComponentProps<"div"> & { value: string; forceMount?: boolean }) {
  const context = useTabsContext();
  const active = context.value === value;
  if (!forceMount && !active) return null;
  return (
    <div
      role="tabpanel"
      id={`${context.baseId}-panel-${value}`}
      aria-labelledby={`${context.baseId}-tab-${value}`}
      data-state={active ? "active" : "inactive"}
      hidden={forceMount && !active ? true : undefined}
      tabIndex={0}
      className={cn(
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/20 focus-visible:ring-offset-2",
        className,
      )}
      {...props}
    />
  );
}
