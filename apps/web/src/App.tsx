import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { BrowserRouter } from "react-router-dom";

import { AppRouter } from "./appRouter";
import { ThemeController } from "./components/themeController";
import { isProblemError } from "./api/client";
import { createQueryCache } from "./api/queryCache";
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
