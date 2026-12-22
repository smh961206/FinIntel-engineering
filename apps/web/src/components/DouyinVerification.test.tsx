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

it("页面可见时领取待处理的抖音安全验证", async () => {
  mockVisibility("visible");
  server.use(
    http.get("*/api/v1/health", () => HttpResponse.json(authHealth())),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get("*/api/v1/auth-sessions/verification", () => HttpResponse.json(pending)),
  );
  render(<App />);
  expect(await screen.findByRole("dialog", { name: "抖音安全验证" })).toBeVisible();
});

it("页面回到前台后立即领取仍在等待的验证", async () => {
  mockVisibility("hidden");
  server.use(
    http.get("*/api/v1/health", () => HttpResponse.json(authHealth())),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get("*/api/v1/auth-sessions/verification", () => HttpResponse.json(pending)),
  );
  render(<App />);
  await screen.findByRole("button", { name: /平台授权/ });
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "抖音安全验证" })).toBeNull());
  mockVisibility("visible");
  document.dispatchEvent(new Event("visibilitychange"));
  expect(await screen.findByRole("dialog", { name: "抖音安全验证" })).toBeVisible();
});
