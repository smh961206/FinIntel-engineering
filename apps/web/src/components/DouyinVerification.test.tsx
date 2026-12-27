import { render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, expect, it, vi } from "vitest";

import { App } from "../App";
import { credentialPageFixture, healthFixture } from "../test/fixtures";
import { server } from "../test/server";

const pending = {
  id: "00000000-0000-4000-8000-000000000811",
  platform: "douyin" as const,
  state: "pending" as const,
  expires_at: new Date(Date.now() + 60000).toISOString(),
  qr_url: null,
  handoff_required: true as const,
};

function authHealth() {
  return {
    ...healthFixture,
    components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
  };
}

function mockVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => state,
  });
}

afterEach(() => {
  mockVisibility("visible");
  vi.useRealTimers();
});

function mockPendingVerification() {
  const connected = vi.fn();
  server.use(
    http.get("*/api/v1/health", () => HttpResponse.json(authHealth())),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get("*/api/v1/auth-sessions/verification", () => HttpResponse.json(pending)),
    // 领取后会直接订阅画面。保持连接到卸载，避免未模拟的断流提前关掉弹窗。
    http.get("*/api/v1/auth-sessions/:id/handoff", ({ request, params }) => {
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          connected(params.id);
          controller.enqueue(new TextEncoder().encode("event: hold\ndata: {}\n\n"));
          request.signal.addEventListener("abort", () => controller.close(), { once: true });
        },
      });
      return new HttpResponse(stream, {
        headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-store" },
      });
    }),
  );
  return connected;
}

it("页面可见时领取待处理的抖音安全验证", async () => {
  mockVisibility("visible");
  const connected = mockPendingVerification();
  render(<App />);
  await waitFor(() => expect(connected).toHaveBeenCalledWith(pending.id));
  expect(screen.getByRole("dialog", { name: "抖音安全验证" })).toBeVisible();
});

it("页面回到前台后立即领取仍在等待的验证", async () => {
  mockVisibility("hidden");
  const connected = mockPendingVerification();
  render(<App />);
  await screen.findByRole("button", { name: /平台授权/ });
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "抖音安全验证" })).toBeNull());
  expect(connected).not.toHaveBeenCalled();
  mockVisibility("visible");
  document.dispatchEvent(new Event("visibilitychange"));
  await waitFor(() => expect(connected).toHaveBeenCalledWith(pending.id));
  expect(screen.getByRole("dialog", { name: "抖音安全验证" })).toBeVisible();
});
