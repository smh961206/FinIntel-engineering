import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { App } from "./App";
import { credentialPageFixture, healthFixture, sessionFixture } from "./test/fixtures";
import { server } from "./test/server";
import { useLayoutStore } from "./stores/layoutStore";

describe("application shell", () => {
  it("loads the formal session and renders the real-data overview", async () => {
    render(<App />);

    expect(await screen.findByRole("heading", { name: "总览" })).toBeVisible();
    expect(screen.getByRole("navigation", { name: "主导航" })).toBeInTheDocument();
    expect(screen.getAllByText("任务中心").length).toBeGreaterThan(0);
    expect(screen.getAllByText("活动任务").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Fake 环境").length).toBeGreaterThan(0);
    const overviewTab = screen.getByRole("tab", { name: "总览" });
    expect(overviewTab).toHaveAttribute("data-pinned", "true");
    expect(overviewTab.parentElement).toHaveClass("sticky", "left-0");

    fireEvent.keyDown(window, { key: "k", ctrlKey: true });

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toBeVisible();
    await waitFor(() => {
      expect(screen.getByPlaceholderText("跳转到页面…")).toHaveFocus();
    });
    expect(dialog).toHaveTextContent("内容与知识库搜索 API 尚未接入");
  });

  it("does not claim logout succeeded when the server does not confirm it", async () => {
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "总览" })).toBeVisible();

    server.use(
      http.post("*/api/v1/session/logout", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Service unavailable",
            status: 503,
            detail: "Logout could not be completed",
            code: "SERVICE_UNAVAILABLE",
            request_id: "logout-test",
            retryable: true,
          },
          { status: 503 },
        ),
      ),
      http.get("*/api/v1/session", () => HttpResponse.json(sessionFixture)),
    );

    await user.click(screen.getByRole("button", { name: "注销" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "注销未被服务端确认，当前会话可能仍然有效",
    );
    expect(screen.getByTestId("overview-page")).toBeVisible();
    expect(screen.queryByRole("heading", { name: "已安全注销" })).not.toBeInTheDocument();
  });

  it("restores the task filter from the URL after a reload-equivalent remount", async () => {
    const user = userEvent.setup();
    useLayoutStore.setState({ taskStateFilter: "" });
    window.history.replaceState({}, "", "/tasks");
    const first = render(<App />);
    expect(await screen.findByRole("heading", { name: "任务中心" })).toBeVisible();

    await user.selectOptions(screen.getByLabelText("状态筛选"), "WAITING_AUTH");
    await waitFor(() => {
      expect(window.location.search).toBe("?state=WAITING_AUTH");
    });

    first.unmount();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "任务中心" })).toBeVisible();
    expect(screen.getByLabelText("状态筛选")).toHaveValue("WAITING_AUTH");
  });

  it("reuses the existing primary-menu tab when the same menu is clicked again", async () => {
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "总览" })).toBeVisible();

    const navigation = screen.getByRole("navigation", { name: "主导航" });
    const tasksButton = within(navigation).getByRole("button", { name: "任务中心" });
    await user.click(tasksButton);
    expect(await screen.findByRole("heading", { name: "任务中心" })).toBeVisible();

    const tabLabels = () =>
      screen
        .getAllByRole("tab")
        .map((tab) => tab.textContent.trim())
        .filter((label) => label.length > 0);
    expect(tabLabels()).toEqual(["总览", "任务中心"]);

    await user.click(tasksButton);
    await waitFor(() => {
      expect(tabLabels()).toEqual(["总览", "任务中心"]);
      expect(screen.getByRole("tab", { name: "任务中心" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });
  });

  it("opens the tab context menu from the keyboard and restores tab focus on Escape", async () => {
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/contents", title: "内容中心" },
        { path: "/tasks", title: "任务中心" },
      ],
    });
    window.history.replaceState({}, "", "/contents");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "内容中心" })).toBeVisible();

    const tab = screen.getByRole("tab", { name: "内容中心" });
    tab.focus();
    fireEvent.keyDown(tab, { key: "F10", shiftKey: true });

    const menu = await screen.findByRole("menu", { name: "标签页操作" });
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual(["关闭当前", "关闭其它", "关闭全部"]);
    expect(within(menu).getByRole("menuitem", { name: "关闭当前" })).toHaveFocus();

    fireEvent.keyDown(menu, { key: "Escape" });
    await waitFor(() => {
      expect(screen.queryByRole("menu", { name: "标签页操作" })).not.toBeInTheDocument();
      expect(tab).toHaveFocus();
    });
  });

  it("CSRF 失效只刷新会话，下一次手动操作才发送新令牌", async () => {
    const user = userEvent.setup();
    const tokens: (string | null)[] = [];
    let refreshed = false;
    server.use(
      http.get("*/api/v1/session", () => {
        refreshed = tokens.length > 0;
        return HttpResponse.json(
          refreshed ? { ...sessionFixture, csrf_token: "fresh-token" } : sessionFixture,
        );
      }),
      http.get("*/api/v1/health", () =>
        HttpResponse.json({
          ...healthFixture,
          components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
        }),
      ),
      http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
      http.post("*/api/v1/auth-sessions", ({ request }) => {
        tokens.push(request.headers.get("X-CSRF-Token"));
        return tokens.length === 1
          ? HttpResponse.json({ code: "CSRF_REJECTED" }, { status: 403 })
          : HttpResponse.json(credentialPageFixture.items[0]);
      }),
    );
    render(<App />);
    const open = async () => {
      await user.click(
        await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" }),
      );
      return screen.findByRole("button", { name: "检查连接" });
    };
    await user.click(await open());
    await waitFor(() => expect(refreshed).toBe(true));
    const next = await screen.findByRole("button", { name: "检查连接" });
    expect(tokens).toEqual([sessionFixture.csrf_token]);
    await user.click(next);
    await waitFor(() => expect(tokens).toEqual([sessionFixture.csrf_token, "fresh-token"]));
  });

  it("uses the private authorization API without simulated controls in auth mode", async () => {
    const user = userEvent.setup();
    let calls = 0;
    server.use(
      http.get("*/api/v1/health", () =>
        HttpResponse.json({
          ...healthFixture,
          components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
        }),
      ),
      http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
      http.post("*/api/v1/auth-sessions", async ({ request }) => {
        expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
        expect(request.headers.get("Idempotency-Key")).toBeTruthy();
        expect(await request.json()).toEqual({ platform: "bilibili", reauthorize: false });
        calls++;
        return HttpResponse.json(credentialPageFixture.items[0]);
      }),
    );
    render(<App />);
    const trigger = await screen.findByRole("button", { name: "平台授权：B站已授权，抖音已过期" });
    await user.click(trigger);
    const panel = await screen.findByRole("dialog", { name: "平台授权" });
    expect(within(panel).queryByText("Fake 预览")).not.toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "扫码授权" })).toBeVisible();
    await user.click(within(panel).getByRole("button", { name: "检查连接" }));
    expect(await within(panel).findByText("连接已确认")).toBeVisible();
    expect(calls).toBe(1);
  });

  it("shows global platform authorization states and updates the Fake preview", async () => {
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "总览" })).toBeVisible();

    const trigger = await screen.findByTestId("platform-auth-trigger");
    await waitFor(() => {
      expect(trigger).toHaveAccessibleName("平台授权：B站已授权，抖音已过期");
    });

    await user.click(trigger);
    const dialog = await screen.findByRole("dialog", { name: "平台授权" });
    expect(within(dialog).getByText("Fake 预览")).toBeVisible();
    expect(within(dialog).getByTestId("platform-credential-bilibili")).toHaveTextContent(
      "Fake B站测试账号",
    );
    const douyin = within(dialog).getByTestId("platform-credential-douyin");
    expect(douyin).toHaveTextContent("已过期");
    expect(douyin).toHaveTextContent("AUTH_EXPIRED");
    expect(
      within(douyin).getByRole("img", { name: "抖音 Fake 预览二维码，不可真实扫描" }),
    ).toBeVisible();
    expect(
      within(dialog).queryByRole("img", { name: "B站 Fake 预览二维码，不可真实扫描" }),
    ).not.toBeInTheDocument();

    const stateSelect = within(dialog).getByLabelText("模拟 抖音 授权状态");
    await user.click(within(douyin).getByRole("button", { name: "模拟 抖音 扫码成功" }));
    await waitFor(() => {
      expect(stateSelect).toHaveValue("valid");
    });
    expect(within(douyin).getByText("可复用本地授权")).toBeVisible();
    expect(
      within(douyin).queryByRole("img", { name: "抖音 Fake 预览二维码，不可真实扫描" }),
    ).not.toBeInTheDocument();

    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: "平台授权" })).not.toBeInTheDocument();
      expect(trigger).toHaveAccessibleName("平台授权：B站已授权，抖音已授权");
    });
  });

  it("does not request platform authorization before local health is ready", async () => {
    let credentialRequests = 0;
    let releaseHealth: () => void = () => undefined;
    const healthGate = new Promise<void>((resolve) => {
      releaseHealth = resolve;
    });
    server.use(
      http.get("*/api/v1/health", async () => {
        await healthGate;
        return HttpResponse.json(healthFixture);
      }),
      http.get("*/api/v1/fake/credentials", () => {
        credentialRequests += 1;
        return HttpResponse.json(credentialPageFixture);
      }),
    );
    render(<App />);

    expect(await screen.findByText("正在加载系统运行状态与任务统计")).toBeVisible();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(credentialRequests).toBe(0);

    releaseHealth();
    await waitFor(() => {
      expect(credentialRequests).toBeGreaterThan(0);
    });
  });
});
