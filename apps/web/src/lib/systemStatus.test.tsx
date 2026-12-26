import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { expect, it, vi } from "vitest";

import type { ApiSchemas } from "../api/client";
import { queryKeys } from "../api/queryKeys";
import { systemStatus } from "./systemStatus";
import { NotificationHealthProvider, useNotificationHealth } from "./useNotificationHealth";

const healthy: ApiSchemas["NotificationHealth"] = {
  status: "ok",
  checked_at: new Date().toISOString(),
  active: 0,
  critical: 0,
  unread: 3,
};
const alert = { ...healthy, status: "attention", active: 2, critical: 1 } as const;

it.each([
  ["degraded", "unknown", alert, "服务异常", "danger"],
  ["degraded", "attention", alert, "服务异常", "danger"],
  ["error", "attention", alert, "状态未知", "unknown"],
  ["ok", "unknown", alert, "状态未知", "unknown"],
  ["pending", "attention", alert, "业务异常 2", "danger"],
  ["ok", "attention", { ...alert, critical: 0 }, "业务异常 2", "warning"],
  ["pending", "ok", healthy, "检查中", "pending"],
  ["ok", "pending", undefined, "检查中", "pending"],
  ["ok", "ok", undefined, "状态未知", "unknown"],
  ["ok", "ok", healthy, "系统正常", "success"],
] as const)(
  "汇总基础服务 %s 和巡检 %s 时优先展示风险并区分未读",
  (service, state, stats, label, tone) => {
    expect(systemStatus(service, state, stats)).toEqual({ label, tone });
  },
);

function subscribe(stats: ApiSchemas["NotificationHealth"]) {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(queryKeys.notificationHealth, stats);
  return renderHook(useNotificationHealth, {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>
        <NotificationHealthProvider>{children}</NotificationHealthProvider>
      </QueryClientProvider>
    ),
  });
}

it("停留在当前页面时，最后一次核验超过 90 秒自动转未知，保留已知未解除异常", () => {
  vi.useFakeTimers();
  try {
    const { result, unmount } = subscribe({
      ...alert,
      checked_at: new Date(Date.now() - 89_000).toISOString(),
    });
    expect(result.current.state).toBe("attention");
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(result.current.state).toBe("attention");
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current.state).toBe("unknown");
    expect(result.current.stats?.active).toBe(2);
    unmount();
  } finally {
    vi.useRealTimers();
  }
});

it.each([
  { checked_at: null },
  { checked_at: "invalid" },
  { checked_at: new Date(Date.now() + 60_000).toISOString() },
  { critical: 1 },
  { active: -1 },
  { unread: NaN },
  { status: "attention" },
  { status: "unknown" },
] as const)("巡检证据缺失或不一致时不显示正常 %j", (patch) => {
  const { result } = subscribe({ ...healthy, ...patch });
  expect(result.current.state).toBe("unknown");
});
