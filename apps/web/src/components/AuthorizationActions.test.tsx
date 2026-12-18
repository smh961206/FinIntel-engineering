import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it, vi } from "vitest";

import { App } from "../App";
import { credentialPageFixture, healthFixture } from "../test/fixtures";
import { server } from "../test/server";

it("抖音二维码轮换时释放旧图，撤图后不保留最后一帧", async () => {
  const user = userEvent.setup();
  const session = {
    id: "00000000-0000-4000-8000-000000000721",
    platform: "douyin",
    state: "pending",
    expires_at: new Date(Date.now() + 60000).toISOString(),
    qr_url: null,
  };
  let requests = 0;
  const release = vi.fn();
  class TestURL extends URL {
    static override createObjectURL = () => `blob:test-${requests}`;
    static override revokeObjectURL = release;
  }
  vi.stubGlobal("URL", TestURL);
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.post("*/api/v1/auth-sessions", () => HttpResponse.json(session)),
    http.get("*/api/v1/auth-sessions/:id", () => HttpResponse.json(session)),
    http.get("*/api/v1/auth-sessions/:id/qr", () => {
      requests++;
      if (requests >= 3) return HttpResponse.json({ code: "NOT_FOUND" }, { status: 404 });
      return new HttpResponse(new Uint8Array([requests]), {
        headers: { "Content-Type": "image/png" },
      });
    }),
  );
  try {
    render(<App />);
    await user.click(
      await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" }),
    );
    await user.click(await screen.findByRole("button", { name: "扫码授权" }));
    const label = "平台授权二维码";
    expect(await screen.findByAltText(label)).toHaveAttribute("src", "blob:test-1");
    await waitFor(() => expect(screen.getByAltText(label)).toHaveAttribute("src", "blob:test-2"), {
      timeout: 2500,
    });
    expect(release).toHaveBeenCalledWith("blob:test-1");
    await waitFor(() => expect(screen.queryByAltText(label)).toBeNull(), { timeout: 2500 });
    expect(release).toHaveBeenCalledWith("blob:test-2");
    expect(requests).toBeGreaterThanOrEqual(3);
  } finally {
    vi.unstubAllGlobals();
  }
}, 10000);

it.each([
  ["SCAN_CHALLENGE", "抖音提示需要本人验证，但未能加载可操作的验证区域，扫码已停止。"],
  ["SCAN_FRAME", "抖音登录页出现未确认的子页面，扫码已停止。"],
  ["SCAN_QR_REJECTED", "抖音二维码未通过核验，扫码已停止。请勿使用之前的二维码。"],
  ["unexpected-private-text", "授权已结束，请重新检查"],
  [undefined, "授权已结束，请重新检查"],
])("抖音扫码停止时仅显示已知原因 %s，不取图或自动重试", async (code, message) => {
  const user = userEvent.setup();
  const session = {
    id: "00000000-0000-4000-8000-000000000721",
    platform: "douyin",
    state: "pending",
    expires_at: new Date(Date.now() + 60000).toISOString(),
    qr_url: null,
  };
  let starts = 0;
  let images = 0;
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.post("*/api/v1/auth-sessions", () => {
      starts++;
      return HttpResponse.json(session);
    }),
    http.get("*/api/v1/auth-sessions/:id", () =>
      HttpResponse.json({ ...session, state: "failed", failure_code: code }),
    ),
    http.get("*/api/v1/auth-sessions/:id/qr", () => {
      images++;
      return new HttpResponse(null, { status: 404 });
    }),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" }));
  await user.click(await screen.findByRole("button", { name: "扫码授权" }));
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByText("unexpected-private-text")).toBeNull();
  expect(screen.queryByAltText("平台授权二维码")).toBeNull();
  expect(starts).toBe(1);
  expect(images).toBe(0);
});

it("本人操作绑定发起页面，失焦后撤图并携带原操作权取消，不请求二维码", async () => {
  const user = userEvent.setup();
  const session = {
    id: "00000000-0000-4000-8000-000000000722",
    platform: "douyin",
    state: "pending",
    expires_at: new Date(Date.now() + 60000).toISOString(),
    qr_url: null,
    handoff_required: true,
  };
  let lease: string | null = null;
  let matched = true;
  let qr = 0;
  let cancelled = 0;
  function verify(request: Request) {
    matched = matched && request.headers.get("x-handoff-lease") === lease;
  }
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.post("*/api/v1/auth-sessions", ({ request }) => {
      lease = request.headers.get("x-handoff-lease");
      return HttpResponse.json(session);
    }),
    http.get("*/api/v1/auth-sessions/:id", ({ request }) => {
      verify(request);
      return HttpResponse.json(session);
    }),
    http.get("*/api/v1/auth-sessions/:id/handoff", ({ request }) => {
      verify(request);
      return HttpResponse.json(
        {
          generation: "a".repeat(32),
          sequence: 1,
          expires_at: new Date(Date.now() + 2000).toISOString(),
          png: "AAAA",
        },
        { headers: { "Cache-Control": "no-store" } },
      );
    }),
    http.get("*/api/v1/auth-sessions/:id/qr", () => {
      qr++;
      return new HttpResponse(null, { status: 404 });
    }),
    http.post("*/api/v1/auth-sessions/:id/cancel", ({ request }) => {
      verify(request);
      cancelled++;
      return HttpResponse.json({ ok: true });
    }),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" }));
  await user.click(await screen.findByRole("button", { name: "扫码授权" }));
  expect(await screen.findByAltText("本人操作区域")).toBeVisible();
  expect(Boolean(lease)).toBe(true);
  window.dispatchEvent(new Event("blur"));
  await waitFor(() => expect(cancelled).toBe(1));
  expect(screen.queryByAltText("本人操作区域")).toBeNull();
  expect(matched).toBe(true);
  expect(qr).toBe(0);
});
