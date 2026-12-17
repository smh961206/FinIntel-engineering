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
