import { QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { BrowserRouter } from "react-router-dom";

import { AppRouter } from "./appRouter";
import { ThemeController } from "./components/themeController";
import { isProblemError } from "./api/client";
import { SessionProvider } from "./session/SessionProvider";
import { SseCoordinator } from "./sse/SseCoordinator";

function shouldRetry(failureCount: number, error: Error): boolean {
  if (failureCount >= 2) {
    return false;
  }
  if (isProblemError(error)) {
    return error.status === 429 || error.status >= 500;
  }
  return true;
}

function createQueryCache(): QueryCache {
  const cache = new QueryCache({
    onError(error, query) {
      if (!isProblemError(error)) return;
      // 失效的直播可能仍在任务来源和对照窗口中可见，后续网络错误也不应使旧详情重新出现。
      const missingLive =
        error.status === 404 &&
        query.queryKey[0] === "live" &&
        (query.queryKey[1] === "detail" || query.queryKey[2] === "playback");
      if (!error.unauthenticated && !error.forbidden && !missingLive) return;
      // 明确拒绝读取后，丢弃旧内容和续页标记，保留错误与手动重试入口。
      query.setState({ data: undefined, dataUpdatedAt: 0, fetchMeta: null });
      const [resource, scope] = query.queryKey;
      if (scope !== "list" && scope !== "usage") return;
      // 其他筛选条件下的缓存可能仍在有效期内，切回时必须重新读取。
      for (const sibling of cache.findAll({ queryKey: [resource, scope], type: "inactive" })) {
        if (sibling !== query) cache.remove(sibling);
      }
      if (resource === "notifications") {
        for (const detail of cache.findAll({ queryKey: [resource, "detail"] })) {
          cache.remove(detail);
        }
      }
    },
  });
  return cache;
}

export function App() {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        queryCache: createQueryCache(),
        defaultOptions: {
          queries: {
            staleTime: 10_000,
            retry: shouldRetry,
          },
          mutations: {
            retry: false,
          },
        },
      }),
  );

  return (
    <QueryClientProvider client={queryClient}>
      <ThemeController />
      <BrowserRouter>
        <SessionProvider>
          <SseCoordinator>
            <AppRouter />
          </SseCoordinator>
        </SessionProvider>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
