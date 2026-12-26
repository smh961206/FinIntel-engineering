import * as React from "react";

import { cn } from "../../lib/utils";
import { choiceNavigation } from "./choice-navigation";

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
  return (
    <div
      role="tablist"
      className={cn(
        "inline-flex w-full items-center justify-center gap-1 text-secondary",
        className,
      )}
      onKeyDown={choiceNavigation(onKeyDown)}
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
        "fi-content-tab inline-flex min-h-8 min-w-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-md px-2.5 py-1.5 text-sm font-medium text-secondary transition-colors duration-150 ease-out hover:bg-surface-muted hover:text-ink active:bg-accent-soft disabled:pointer-events-none disabled:opacity-50 data-[state=active]:text-accent",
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
