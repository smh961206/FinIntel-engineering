import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { App } from "./App";
import { credentialPageFixture, healthFixture, sessionFixture, taskFixture } from "./test/fixtures";
import { server } from "./test/server";
import { useLayoutStore } from "./stores/layoutStore";

describe("application shell", () => {
  it("loads the formal session and renders the real-data overview", async () => {
    render(<App />);

    expect(await screen.findByRole("heading", { name: "总览" })).toBeVisible();
    expect(screen.getByRole("navigation", { name: "主导航" })).toBeInTheDocument();
    expect(screen.getAllByText("任务中心").length).toBeGreaterThan(0);
    expect((await screen.findAllByText("活动任务")).length).toBeGreaterThan(0);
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

  it("总览保留平台标识和重试信息，区分已知、未知进度和成功任务", async () => {
    const items = [
      { ...taskFixture, kind: "bilibili.live", state: "RUNNING", progress: 0.35, attempt_no: 2 },
      {
        ...taskFixture,
        id: "abcdefgh-102",
        kind: "ai.fake",
        state: "SUCCESS",
        progress: 1,
        attempt_no: 1,
      },
      { ...taskFixture, id: "ijklmnop-103", state: "RUNNING" },
    ];
    server.use(http.get("*/api/v1/tasks", () => HttpResponse.json({ items, next_cursor: null })));
    render(<App />);
    const list = within(await screen.findByRole("region", { name: "任务动态" }));
    const running = await list.findByRole("link", { name: /bilibili.live/ });
    expect(running.querySelector("svg rect[fill='#FB7299']")).toBeInTheDocument();
    expect(running).toHaveTextContent("第 2 次尝试");
    expect(within(running).getByRole("progressbar")).toHaveAttribute("aria-valuenow", "35");
    const success = list.getByRole("link", { name: /AI 模拟任务/ });
    expect(success).toHaveTextContent("#abcdefgh");
    expect(within(success).getByText("2026/12/14 08:00:00")).toHaveAttribute(
      "datetime",
      taskFixture.updated_at,
    );
    expect(success).not.toHaveTextContent(/100%|尝试/);
    expect(within(success).queryByRole("progressbar")).toBeNull();
    const unknown = list.getByRole("link", { name: /运行时模拟任务/ });
    expect(unknown).toHaveTextContent("进度未知");
    expect(within(unknown).getByRole("progressbar")).not.toHaveAttribute("aria-valuenow");
  });

  it("总览按监控状态筛选，重复点击恢复全部，系统信息按需展开", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/live-monitors", () =>
        HttpResponse.json({
          items: [
            {
              account_id: "a",
              creator_id: "1",
              platform: "douyin",
              name: "开播账号",
              state: "LIVE",
              reason: null,
            },
            {
              account_id: "b",
              creator_id: "2",
              platform: "bilibili",
              name: "离线账号",
              state: "OFFLINE",
              reason: null,
            },
          ],
        }),
      ),
      http.get("*/api/v1/creators", () => HttpResponse.json({ items: [], next_cursor: null })),
    );
    render(<App />);
    const metric = await screen.findByRole("button", { name: /正在直播.*1/ });
    await user.click(metric);
    expect(screen.queryByText("离线账号")).toBeNull();
    expect(screen.getByText("开播账号")).toBeVisible();
    await user.click(metric);
    expect(screen.getByText("离线账号")).toBeVisible();
    expect(screen.queryByText("系统运行")).toBeNull();
    await user.click(await screen.findByRole("button", { name: "本地服务正常" }));
    expect(screen.getByText("系统组件")).toBeVisible();
  });

  it("监控接口失败时保留任务并允许单独重试", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/live-monitors", () => new HttpResponse(null, { status: 503 }), {
        once: true,
      }),
    );
    render(<App />);
    const monitors = within(await screen.findByRole("region", { name: "直播监控" }));
    expect(await monitors.findByRole("alert")).toHaveTextContent("暂时无法读取直播监控");
    expect(await screen.findByRole("link", { name: /运行时模拟任务/ })).toBeVisible();
    await user.click(monitors.getByRole("button", { name: "重试直播监控" }));
    expect(await monitors.findByRole("link", { name: "博主管理" })).toBeVisible();
  });

  it("总览指标可筛选任务，保留详情入口且无常驻刷新按钮", async () => {
    const user = userEvent.setup();
    render(<App />);
    const overview = within(await screen.findByTestId("overview-page"));
    await user.click(await overview.findByRole("button", { name: /近期异常/ }));
    expect(overview.getByText("近期没有异常任务")).toBeVisible();
    await user.click(overview.getByRole("button", { name: /活动任务/ }));
    expect(overview.getByRole("button", { name: "活动" })).toHaveAttribute("aria-pressed", "true");
    expect(overview.getByRole("link", { name: /运行时模拟任务/ })).toHaveAttribute(
      "href",
      "/tasks/00000000-0000-4000-8000-000000000101",
    );
    expect(overview.queryByRole("button", { name: /刷新/ })).not.toBeInTheDocument();
  });

  it.each([
    ["valid", "小***明", "小***明"],
    ["valid", null, "已登录，账号信息未获取"],
    ["valid", "不应暴露原名", "已登录，账号信息未获取"],
    ["expired", "旧***名", "登录已失效"],
    ["missing", null, "尚未登录"],
    ["revoked", "旧***名", "尚未登录"],
    ["unknown", "旧***名", "登录状态待确认"],
  ])("真实授权面板 %s 只显示当前可用的脱敏昵称或提示 %s", async (state, name, label) => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/health", () =>
        HttpResponse.json({
          ...healthFixture,
          components: [{ name: "runtime", status: "mode:auth" }],
        }),
      ),
      http.get("*/api/v1/credentials", () =>
        HttpResponse.json({
          ...credentialPageFixture,
          items: credentialPageFixture.items.map((item) =>
            item.platform === "bilibili" ? { ...item, state, display_name: name } : item,
          ),
        }),
      ),
    );
    render(<App />);
    await user.click(await screen.findByTestId("platform-auth-trigger"));
    const card = await screen.findByTestId("platform-credential-bilibili");
    expect(within(card).getByText(label)).toBeVisible();
    expect(card).not.toHaveTextContent(/不应暴露原名|旧\*{3}名/);
    for (const platform of ["bilibili", "douyin"])
      expect(
        screen
          .getByTestId("platform-credential-" + platform)
          .querySelector("svg[viewBox='0 0 36 36']"),
      ).toBeInTheDocument();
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

  it("恢复详情标签时更新名称，保留短 ID 并独立关闭", async () => {
    const user = userEvent.setup();
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/creators/7d2a934a-1234", title: "博主管理 · 7d2a934a…" },
        { path: "/tasks/ec5efd6b-1234", title: "任务中心 · ec5efd6b…" },
        { path: "/tasks/102cc57f-5678", title: "任务中心 · 102cc57f…" },
      ],
    });
    render(<App />);
    expect(await screen.findByRole("tab", { name: "博主档案 · 7d2a934a…" })).toBeVisible();
    expect(screen.getByRole("tab", { name: "任务详情 · ec5efd6b…" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "关闭 任务详情 · ec5efd6b…" }));
    expect(screen.queryByRole("tab", { name: "任务详情 · ec5efd6b…" })).toBeNull();
    expect(screen.getByRole("tab", { name: "任务详情 · 102cc57f…" })).toBeVisible();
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
    const trigger = await screen.findByRole("button", {
      name: "平台授权：B站已授权，抖音已过期",
    });
    expect(trigger.querySelectorAll('svg[viewBox="0 0 36 36"]')).toHaveLength(2);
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
      expect(trigger).toHaveAccessibleName("模拟平台授权：B站已授权，抖音已过期");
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
      expect(trigger).toHaveAccessibleName("模拟平台授权：B站已授权，抖音已授权");
    });
  });

  it("会话建立前只显示启动状态，认证中锁定表单，失败后可继续编辑", async () => {
    const user = userEvent.setup();
    let releaseSession!: () => void;
    const sessionGate = new Promise<void>((resolve) => {
      releaseSession = resolve;
    });
    let releaseLogin!: () => void;
    const loginGate = new Promise<void>((resolve) => {
      releaseLogin = resolve;
    });
    let requests = 0;
    server.use(
      http.get("*/api/v1/session", async () => {
        await sessionGate;
        return HttpResponse.json({
          ...sessionFixture,
          authenticated: false,
          password_required: true,
        });
      }),
      http.post("*/api/v1/session/login", async () => {
        requests++;
        await loginGate;
        return HttpResponse.json(
          { title: "请重试", status: 400, code: "BAD_REQUEST" },
          { status: 400 },
        );
      }),
    );
    render(<App />);
    expect(screen.getByRole("status")).toHaveTextContent("正在连接本地 FinIntel 服务");
    expect(screen.queryByRole("navigation")).toBeNull();
    releaseSession();
    const password = await screen.findByLabelText("本地密码");
    await user.type(password, "offline-fixture");
    const enter = screen.getByRole("button", { name: "进入 FinIntel" });
    try {
      await user.click(enter);
      expect(enter).toBeDisabled();
      expect(enter).toHaveAttribute("aria-busy", "true");
      expect(password).toBeDisabled();
      enter.click();
    } finally {
      releaseLogin();
    }
    expect(await screen.findByRole("alert")).toHaveTextContent("登录失败");
    expect(requests).toBe(1);
    expect(enter).toBeEnabled();
    expect(password).toBeEnabled();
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

    expect(await screen.findByText("检查服务中")).toBeVisible();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(credentialRequests).toBe(0);

    releaseHealth();
    await waitFor(() => {
      expect(credentialRequests).toBeGreaterThan(0);
    });
  });
});
