import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it, vi, onTestFinished } from "vitest";

import { App } from "../App";
import { credentialPageFixture, healthFixture } from "../test/fixtures";
import { server } from "../test/server";

it("平台授权标题只显示一个盾牌图标", async () => {
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: /平台授权：/ }));
  const dialog = await screen.findByRole("dialog", { name: "平台授权" });
  const heading = within(dialog).getByRole("heading", { name: "平台授权" });
  expect(heading.querySelectorAll("svg")).toHaveLength(1);
});

it("常驻页面能发现后台登录失效，不自动发起扫码", async () => {
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  onTestFinished(() => {
    vi.useRealTimers();
  });
  let expired = false;
  const start = vi.fn();
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () =>
      HttpResponse.json({
        ...credentialPageFixture,
        items: credentialPageFixture.items.map((item) =>
          expired && item.platform === "bilibili"
            ? { ...credentialPageFixture.items[1], platform: "bilibili", display_name: null }
            : item,
        ),
      }),
    ),
    http.post("*/api/v1/auth-sessions", () => {
      start();
      return HttpResponse.json({}, { status: 409 });
    }),
  );
  render(<App />);
  await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" });
  expired = true;
  await vi.advanceTimersByTimeAsync(15_000);
  expect(
    await screen.findByRole("button", { name: "平台授权：B站已过期，抖音已过期" }),
  ).toBeVisible();
  expect(start).not.toHaveBeenCalled();
});

it("抖音二维码轮换时释放旧图，撤图后不保留最后一帧", async () => {
  const user = userEvent.setup();
  const session = {
    id: "00000000-0000-4000-8000-000000000721",
    platform: "douyin",
    state: "pending",
    expires_at: new Date(Date.now() + 60000).toISOString(),
    qr_url: null,
  };
  const cancel = vi.fn();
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
    http.post("*/api/v1/auth-sessions/:id/cancel", ({ request }) => {
      cancel(request.headers.get("X-Handoff-Lease"));
      return HttpResponse.json({ ok: true });
    }),
    http.get(`*/api/v1/auth-sessions/${session.id}`, () => HttpResponse.json(session)),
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
    window.dispatchEvent(new Event("pagehide"));
    await waitFor(() =>
      expect(cancel).toHaveBeenCalledWith(expect.stringMatching(/^[a-f0-9]{64}$/)),
    );
  } finally {
    vi.unstubAllGlobals();
  }
}, 10000);

const scanSessionId = "00000000-0000-4000-8000-000000000724";

async function openDouyinScan(
  read: (n: number) => Response,
  qr: (n: number) => Response = () => new HttpResponse(null, { status: 404 }),
) {
  const user = userEvent.setup();
  const activity = { starts: 0, reads: 0, images: 0, leases: new Set<string | null>() };
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.post("*/api/v1/auth-sessions", ({ request }) => {
      activity.starts++;
      activity.leases.add(request.headers.get("X-Handoff-Lease"));
      return scanState("pending");
    }),
    http.get(`*/api/v1/auth-sessions/${scanSessionId}`, ({ request }) => {
      activity.leases.add(request.headers.get("X-Handoff-Lease"));
      return read(++activity.reads);
    }),
    http.get("*/api/v1/auth-sessions/:id/qr", ({ request }) => {
      activity.leases.add(request.headers.get("X-Handoff-Lease"));
      return qr(++activity.images);
    }),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" }));
  await user.click(await screen.findByRole("button", { name: "扫码授权" }));
  return activity;
}

function scanState(state: "pending" | "scanned" | "confirmed") {
  return HttpResponse.json({
    id: scanSessionId,
    platform: "douyin",
    state,
    expires_at: new Date(Date.now() + 60000).toISOString(),
    qr_url: null,
  });
}

it("已扫码后会话读取短暂失败，继续原会话直至确认", async () => {
  // 让交互和 MSW 正常调度，在每次状态可见后推进轮询与退避。
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
  onTestFinished(() => {
    vi.useRealTimers();
  });
  const activity = await openDouyinScan((n) =>
    n === 2
      ? new HttpResponse(null, { status: 503 })
      : scanState(n === 1 ? "scanned" : "confirmed"),
  );
  expect(await screen.findByText("已扫码，正在复验")).toBeVisible();
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(await screen.findByText("正在重新连接授权会话", {}, { timeout: 2000 })).toBeVisible();
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  expect(await screen.findByText("授权已确认", {}, { timeout: 2000 })).toBeVisible();
  expect(activity).toMatchObject({ starts: 1, reads: 3, images: 0 });
  expect([...activity.leases]).toEqual([expect.stringMatching(/^[a-f0-9]{64}$/)]);
});

it("取图网络中断立即撤图，恢复后只显示新图", async () => {
  const release = vi.fn();
  class TestURL extends URL {
    static override createObjectURL = vi
      .fn()
      .mockReturnValueOnce("blob:old")
      .mockReturnValue("blob:new");
    static override revokeObjectURL = release;
  }
  vi.stubGlobal("URL", TestURL);
  onTestFinished(() => {
    vi.unstubAllGlobals();
  });
  const activity = await openDouyinScan(
    (n) => scanState(n > 3 ? "confirmed" : "pending"),
    (n) =>
      n === 2
        ? HttpResponse.error()
        : new HttpResponse(new Uint8Array([n]), {
            headers: { "Content-Type": "image/png" },
          }),
  );
  const label = "平台授权二维码";
  expect(await screen.findByAltText(label)).toHaveAttribute("src", "blob:old");
  expect(await screen.findByText("正在重新连接授权会话", {}, { timeout: 2000 })).toBeVisible();
  expect(screen.queryByAltText(label)).toBeNull();
  expect(release).toHaveBeenCalledWith("blob:old");
  expect(await screen.findByAltText(label, {}, { timeout: 2000 })).toHaveAttribute(
    "src",
    "blob:new",
  );
  expect(await screen.findByText("授权已确认", {}, { timeout: 2000 })).toBeVisible();
  expect(activity).toMatchObject({ starts: 1, reads: 4, images: 3 });
  expect(activity.leases.size).toBe(1);
}, 8000);

it.each([403, 429])("扫码读取被拒绝或冷却超过页面心跳时停止轮询 %i", async (status) => {
  const activity = await openDouyinScan(
    () => new HttpResponse(null, { status, headers: { "Retry-After": "60" } }),
  );
  expect(
    await screen.findByText(status === 403 ? /当前页面没有操作权限/ : /扫码连接中断/),
  ).toBeVisible();
  expect(screen.queryByRole("button", { name: "取消扫码" })).toBeNull();
  expect(activity).toMatchObject({ starts: 1, reads: 1, images: 0 });
});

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
    http.get(`*/api/v1/auth-sessions/${session.id}`, () =>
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

it.each(["失焦", "Escape", "取消扫码", "等待验证结果"])(
  "独立验证弹窗处理%s并保留授权抽屉",
  async (mode) => {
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
    let subscriptions = 0;
    let push: (event: string) => void = () => {};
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
      http.get(`*/api/v1/auth-sessions/${session.id}`, ({ request }) => {
        verify(request);
        return HttpResponse.json(session);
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
    // 用原生流模拟长连接，避免 HTTP 拦截器在取消流时重复触发底层结束事件。
    const previousFetch = globalThis.fetch;
    const streamFetch = vi.spyOn(globalThis, "fetch").mockImplementation((request, init) => {
      if (
        !(request instanceof Request) ||
        !request.url.endsWith("/handoff") ||
        request.method !== "GET"
      )
        return previousFetch(request, init);
      verify(request);
      subscriptions++;
      matched = matched && request.headers.get("accept") === "text/event-stream";
      return Promise.resolve(
        new Response(
          new ReadableStream<Uint8Array>({
            start(controller) {
              request.signal.addEventListener("abort", () => controller.close(), { once: true });
              const encoder = new TextEncoder();
              push = (event) => controller.enqueue(encoder.encode(event));
              push("event: fra");
              push(
                "me\ndata: " +
                  JSON.stringify({
                    generation: "a".repeat(32),
                    sequence: 1,
                    expires_at: new Date(Date.now() + 2000).toISOString(),
                    png: "AAAA",
                  }) +
                  "\n\n",
              );
            },
          }),
          { headers: { "Cache-Control": "no-store", "Content-Type": "text/event-stream" } },
        ),
      );
    });
    onTestFinished(() => {
      streamFetch.mockRestore();
    });
    render(<App />);
    await user.click(
      await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" }),
    );
    await user.click(await screen.findByRole("button", { name: "扫码授权" }));
    expect(await screen.findByAltText("本人操作区域")).toBeVisible();
    expect(Boolean(lease)).toBe(true);
    const dialog = await screen.findByRole("dialog", { name: "抖音安全验证" });
    expect(screen.queryByRole("button", { name: "重开登录页" })).toBeNull();
    expect(dialog).toContainElement(screen.getByAltText("本人操作区域"));
    expect(screen.getByTestId("platform-credential-douyin")).not.toContainElement(dialog);
    expect(dialog).not.toHaveTextContent("请本人拖动滑块");
    if (mode === "等待验证结果") {
      push("event: hold\ndata: null\n\n");
      const previous = screen.getByAltText("本人操作区域");
      expect(subscriptions).toBe(1);
      expect(screen.getByAltText("本人操作区域")).toBe(previous);
      expect(dialog).not.toHaveTextContent("正在等待抖音更新验证结果");
      expect(screen.getByRole("dialog", { name: "抖音安全验证" })).toBe(dialog);
      expect(cancelled).toBe(0);
    }
    if (mode === "失焦") {
      const image = screen.getByAltText("本人操作区域");
      window.dispatchEvent(new Event("blur"));
      expect(image).toBeVisible();
      expect(cancelled).toBe(0);
      window.dispatchEvent(new Event("focus"));
      expect(screen.getByAltText("本人操作区域")).toBe(image);
      expect(screen.getByRole("dialog", { name: "抖音安全验证" })).toBe(dialog);
      await user.keyboard("{Escape}");
    } else if (mode === "Escape") await user.keyboard("{Escape}");
    else await user.click(screen.getByRole("button", { name: "取消扫码" }));
    await waitFor(() => expect(cancelled).toBe(1));
    expect(screen.queryByAltText("本人操作区域")).toBeNull();
    expect(await screen.findByRole("button", { name: "扫码授权" })).toBeVisible();
    expect(matched).toBe(true);
    expect(qr).toBe(0);
  },
);

it("另一页面占用抖音扫码时提示冲突", async () => {
  const user = userEvent.setup();
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.post("*/api/v1/auth-sessions", () => HttpResponse.json({}, { status: 409 })),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" }));
  await user.click(await screen.findByRole("button", { name: "扫码授权" }));
  expect(await screen.findByText(/扫码请求冲突/)).toBeVisible();
});

it("两平台未知状态显示复核计划，手动检查仅调用复核接口", async () => {
  const user = userEvent.setup();
  const scan = vi.fn();
  const checked: string[] = [];
  const unknown = credentialPageFixture.items.map((item) => ({
    ...item,
    state: "unknown" as const,
    reusable: false,
    requires_scan: false,
    error_code: "AUTH_CHECK_UNKNOWN",
    check_phase: "retry_wait" as const,
    check_reason: "NO_RESPONSE" as const,
    next_check_at: "2026-12-19T05:00:00Z",
  }));
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () =>
      HttpResponse.json({ items: unknown, next_cursor: null }),
    ),
    http.post("*/api/v1/credentials/:platform/recheck", ({ params }) => {
      checked.push(String(params.platform));
      return HttpResponse.json(unknown.find((item) => item.platform === params.platform));
    }),
    http.post("*/api/v1/auth-sessions", () => {
      scan();
      return HttpResponse.json({}, { status: 409 });
    }),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "平台授权：B站待复核，抖音待复核" }));
  expect(screen.getAllByText("未取得预期响应")).toHaveLength(2);
  expect(screen.getAllByText("下次检查")).toHaveLength(2);
  for (const button of screen.getAllByRole("button", { name: "重新检查连接" })) {
    await user.click(button);
    await waitFor(() => expect(button).not.toBeDisabled());
  }
  expect(checked).toEqual(["bilibili", "douyin"]);
  expect(scan).not.toHaveBeenCalled();
});

it.each([408, 503])(
  "双平台状态刷新返回 %i 时保留扫码，恢复后同步直播监控",
  async (status) => {
    const user = userEvent.setup();
    const session = {
      id: "00000000-0000-4000-8000-000000000723",
      platform: "douyin",
      state: "scanned",
      expires_at: new Date(Date.now() + 60000).toISOString(),
      qr_url: null,
    };
    const cancel = vi.fn();
    const monitors = vi.fn();
    let disrupted = false;
    server.use(
      http.get("*/api/v1/health", () =>
        HttpResponse.json({
          ...healthFixture,
          components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
        }),
      ),
      http.get("*/api/v1/live-monitors", () => {
        monitors();
        return HttpResponse.json({ items: [] });
      }),
      http.get("*/api/v1/credentials", () =>
        disrupted ? HttpResponse.json({}, { status }) : HttpResponse.json(credentialPageFixture),
      ),
      http.post("*/api/v1/auth-sessions", () => HttpResponse.json(session)),
      http.get("*/api/v1/auth-sessions/" + session.id, () => HttpResponse.json(session)),
      http.post("*/api/v1/auth-sessions/:id/cancel", () => {
        cancel();
        return HttpResponse.json({ ok: true });
      }),
      http.post("*/api/v1/credentials/bilibili/recheck", () => {
        disrupted = true;
        return HttpResponse.json(credentialPageFixture.items[0]);
      }),
    );
    window.history.replaceState({}, "", "/live");
    render(<App />);
    await user.click(
      await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" }),
    );
    await user.click(await screen.findByRole("button", { name: "扫码授权" }));
    expect(await screen.findByText("已扫码，正在复验")).toBeVisible();
    await waitFor(() => expect(monitors).toHaveBeenCalled());
    monitors.mockClear();
    await user.click(screen.getByRole("button", { name: "检查连接" }));
    await waitFor(() => expect(monitors).toHaveBeenCalled());
    const retry = await screen.findByRole(
      "button",
      { name: "重试平台授权状态" },
      { timeout: 5500 },
    );
    expect(screen.getByText("已扫码，正在复验")).toBeVisible();
    expect(screen.queryByText("已授权")).toBeNull();
    expect(screen.queryByRole("button", { name: "重新授权" })).toBeNull();
    expect(cancel).not.toHaveBeenCalled();
    disrupted = false;
    await user.click(retry);
    expect(await screen.findByRole("button", { name: "检查连接" })).toBeVisible();
    expect(screen.getByText("已扫码，正在复验")).toBeVisible();
    expect(cancel).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "取消扫码" }));
    await waitFor(() => expect(cancel).toHaveBeenCalledTimes(1));
  },
  10000,
);
