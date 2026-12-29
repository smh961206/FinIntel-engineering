import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import {
  credentialPageFixture,
  externalServicesFixture,
  healthFixture,
  sessionFixture,
  taskFixture,
} from "./test/fixtures";
import type { ApiSchemas } from "./api/client";
import { server } from "./test/server";
import { useLayoutStore } from "./stores/layoutStore";

beforeAll(async () => {
  await import("./pages/OverviewPage");
  await import("./components/ui/date-range-editor");
});

describe("application shell", () => {
  it("loads the formal session and renders the real-data overview", async () => {
    render(<App />);

    expect(await screen.findByRole("heading", { name: "总览" }, { timeout: 5000 })).toBeVisible();
    expect(screen.getByRole("navigation", { name: "主导航" })).toBeInTheDocument();
    expect(screen.getAllByText("任务中心").length).toBeGreaterThan(0);
    expect(await screen.findByRole("region", { name: "近期直播" })).toBeVisible();
    expect(await screen.findByText("暂无直播记录")).toBeVisible();
    expect(screen.queryByText("会话已验证")).toBeNull();
    expect(screen.queryByText("会话未验证")).toBeNull();
    expect(await screen.findByTitle("打开任务中心")).toHaveAttribute("href", "/tasks");
    expect(screen.getByRole("link", { name: /今日费用/, hidden: true })).toHaveAttribute(
      "href",
      "/settings/billing",
    );
    const taskFeed = within(
      await screen.findByRole("region", { name: "任务动态" }, { timeout: 5000 }),
    );
    expect(await taskFeed.findByText("1 项进行中", {}, { timeout: 5000 })).toBeVisible();
    expect(taskFeed.queryByText("运行时模拟任务")).toBeNull();
    expect(taskFeed.queryByText(/需要处理/)).toBeNull();
    expect(taskFeed.getByRole("link", { name: "1 项进行中" })).toHaveAttribute(
      "href",
      "/tasks?from=overview&state=active",
    );
    for (const label of ["今日简报", "每日播报", "智能推荐", "正在直播", "关键指标"]) {
      expect(screen.queryByRole("region", { name: label })).toBeNull();
    }
    const overviewTab = screen.getByRole("tab", { name: "总览" });
    expect(overviewTab).toHaveAttribute("data-pinned", "true");
    expect(overviewTab.parentElement).toHaveClass("sticky", "left-0");

    fireEvent.keyDown(window, { key: "k", ctrlKey: true });

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toBeVisible();
    await waitFor(() => {
      expect(screen.getByPlaceholderText("搜索页面、博主、直播或任务…")).toHaveFocus();
    });
    expect(dialog).toHaveTextContent("暂不支持搜索正文");
  });

  it("总览同时展示今日与本月调用费用并可进入用量与费用明细", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/external-services", () =>
        HttpResponse.json({
          ...externalServicesFixture,
          budget: {
            ...externalServicesFixture.budget,
            day_spent: "3.2242058",
            day_tokens: 12345,
            month_spent: "21.17525165",
          },
        }),
      ),
    );
    render(<App />);

    const card = await screen.findByRole("region", { name: "用量与费用" }, { timeout: 5000 });
    expect(await within(card).findByText("今日费用", {}, { timeout: 5000 })).toBeVisible();
    expect(within(card).getByText("用量 12,345 Token")).toBeVisible();
    expect(within(card).getByText("¥3.22")).toBeVisible();
    expect(within(card).getByText("本月费用")).toBeVisible();
    expect(within(card).getByText("¥21.18")).toBeVisible();
    expect(
      within(card).getByText(/按北京时间的结算日期统计，含估算费用，待对账不计入/),
    ).toBeVisible();
    const details = within(card).getByRole("link", { name: "查看明细" });
    expect(details).toHaveAttribute("href", "/settings/billing?tab=calls");

    await user.click(details);
    expect(await screen.findByRole("button", { name: "返回费用概览" })).toBeVisible();
    expect(window.location.pathname + window.location.search).toBe("/settings/billing?tab=calls");
    expect(
      await screen.findByRole("heading", { name: "调用记录" }, { timeout: 5000 }),
    ).toBeVisible();
    expect(
      within(screen.getByRole("navigation", { name: "设置分区" })).getByRole("link", {
        name: "用量与费用",
      }),
    ).toHaveAttribute("aria-current", "page");
  });

  it("总览优先展示前五项待处理任务，统计分开且可查看进行中任务", async () => {
    const user = userEvent.setup();
    const requests: URL[] = [];
    const tasks: ApiSchemas["Task"][] = Array.from({ length: 7 }, (_, index) => ({
      ...taskFixture,
      id: `00000000-0000-4000-8000-${String(index + 301).padStart(12, "0")}`,
      kind: "live.topics",
      stage: null,
      content_id: "00000000-0000-4000-8000-000000000401",
      context: {
        content_title: index === 0 ? "盘后复盘" : `直播 ${index}`,
        creator_name: "海风说财经",
        platform: "douyin",
        live_session_id: null,
        scope: null,
        result_summary: null,
        simulated: false,
      },
      state: index === 0 ? "WAITING_AUTH" : "FAILED",
      progress: index === 0 ? 0.42 : null,
      attempt_no: 1,
    }));
    server.use(
      http.get("*/api/v1/tasks", ({ request }) => {
        requests.push(new URL(request.url));
        return HttpResponse.json({
          summary: { active: 3, attention: tasks.length },
          items: tasks.slice(0, 5),
          total_count: tasks.length,
          next_cursor: "next",
        });
      }),
    );
    render(<App />);

    const region = within(
      await screen.findByRole("region", { name: "任务动态" }, { timeout: 5000 }),
    );
    expect(await region.findByText("盘后复盘", {}, { timeout: 5000 })).toBeVisible();
    expect(region.getByText("3 项进行中")).toBeVisible();
    expect(region.getByText("需要处理 · 7")).toBeVisible();
    expect(region.getByRole("link", { name: "查看全部待处理" })).toHaveAttribute(
      "href",
      "/tasks?focus=attention",
    );
    expect(region.getByText("显示前 5 项，另有 2 项可在任务中心查看。")).toBeVisible();
    expect(region.getByRole("progressbar", { name: "实时主题时间轴进度" })).toHaveAttribute(
      "aria-valuenow",
      "42",
    );
    expect(region.queryByText("直播 5")).not.toBeInTheDocument();
    expect(region.getByRole("link", { name: /盘后复盘/ })).toHaveAttribute(
      "href",
      `/tasks/${tasks[0]?.id}`,
    );
    expect(requests).toHaveLength(1);
    expect(requests[0]?.searchParams.has("states")).toBe(false);
    expect(requests[0]?.searchParams.get("focus")).toBe("attention");
    expect(requests[0]?.searchParams.get("include_summary")).toBe("true");
    expect(requests[0]?.searchParams.get("limit")).toBe("5");

    await user.click(region.getByRole("link", { name: "3 项进行中" }));
    expect(
      await screen.findByRole("heading", { name: "任务中心" }, { timeout: 5000 }),
    ).toBeVisible();
    expect(window.location.pathname + window.location.search).toBe(
      "/tasks?from=overview&state=active",
    );
  });

  it("任务列表失权时同步清除总览中仍在展示的任务和计数", async () => {
    server.use(
      http.get("*/api/v1/tasks", ({ request }) =>
        new URL(request.url).searchParams.has("q")
          ? HttpResponse.json({ code: "FORBIDDEN" }, { status: 403 })
          : HttpResponse.json({
              items: [{ ...taskFixture, state: "WAITING_AUTH" }],
              summary: { active: 1 },
              total_count: 1,
              next_cursor: null,
            }),
      ),
    );
    render(<App />);
    const feed = within(await screen.findByRole("region", { name: "任务动态" }));
    expect(await feed.findByText("运行时模拟任务")).toBeVisible();
    expect(feed.getByText("1 项进行中")).toBeVisible();
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    fireEvent.change(await screen.findByPlaceholderText("搜索页面、博主、直播或任务…"), {
      target: { value: "任务" },
    });
    expect(
      await feed.findByText("暂时无法读取任务动态", {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(feed.queryByText("运行时模拟任务")).toBeNull();
    expect(feed.queryByText("1 项进行中")).toBeNull();
  });

  const active: ApiSchemas["LiveSession"] = {
    id: "active-session",
    creator_id: "1",
    creator_name: "开播账号",
    title: "抖音实时分析",
    content_id: "live-content",
    platform: "douyin",
    platform_state: "LIVE",
    session_state: "ACTIVE",
    recording_state: "RECORDING",
    ai_state: "UNKNOWN",
    started_at: "2026-12-17T23:58:00Z",
    ended_at: null,
    recorded_ms: 360000,
    lag_ms: null,
    revision: 1,
    detected_at: "2026-12-18T00:00:00Z",
  };
  const archived: ApiSchemas["LiveSession"] = {
    ...active,
    id: "archived-session",
    creator_id: "2",
    creator_name: "历史博主",
    title: "B站历史分析",
    platform: "bilibili",
    platform_state: "OFFLINE",
    session_state: "CLOSED",
    recording_state: "STOPPED",
    started_at: null,
    detected_at: "2026-12-17T15:59:00Z",
    ended_at: "2026-12-17T16:01:00Z",
  };

  it("总览只展示确认开播的账号，场次存在时直接打开详情，历史记录按北京时间分组", async () => {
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
              platform_nickname: "当前抖音昵称",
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
            {
              account_id: "c",
              creator_id: "3",
              platform: "douyin",
              name: "等待场次",
              platform_nickname: "候场平台昵称",
              state: "LIVE",
              reason: null,
            },
            {
              account_id: "d",
              creator_id: "4",
              platform: "douyin",
              name: "未知账号",
              state: "UNKNOWN",
              reason: "AUTH",
            },
          ],
        }),
      ),
      http.get("*/api/v1/live-sessions", () =>
        HttpResponse.json({
          items: [
            { ...active, avatar_account_id: "a", platform_nickname: "本场抖音昵称" },
            { ...archived, platform_nickname: "历史B站昵称" },
          ],
          next_cursor: null,
        }),
      ),
    );
    render(<App />);
    const live = within(await screen.findByRole("region", { name: "正在直播" }));
    await waitFor(() =>
      expect(live.getByRole("link", { name: /本场抖音昵称/ })).toHaveAttribute(
        "href",
        "/live/active-session",
      ),
    );
    expect(live.getByRole("link", { name: /候场平台昵称/ })).toHaveAttribute(
      "href",
      "/live?monitor=c",
    );
    expect(live.queryByText("当前抖音昵称")).toBeNull();
    expect(live.queryByText("开播账号")).toBeNull();
    expect(live.getByText("抖音实时分析")).toBeVisible();
    expect(live.queryByText("离线账号")).toBeNull();
    expect(live.queryByText("未知账号")).toBeNull();
    const feed = within(screen.getByRole("region", { name: "近期直播" }));
    expect(await feed.findByRole("link", { name: /历史B站昵称/ })).toHaveAttribute(
      "href",
      "/live/archived-session",
    );
    expect(feed.getByText("2026/12/17")).toBeVisible();
    expect(feed.getByText("2026/12/17 23:59")).toBeVisible();
    expect(feed.getByText("#archived")).toBeVisible();
    expect(feed.getByText("B站历史分析")).toBeVisible();
    expect(feed.queryByText("历史博主")).toBeNull();
    expect(feed.queryByText("开播账号")).toBeNull();
    await user.click(feed.getByRole("button", { name: "B站" }));
    expect(live.getByRole("link", { name: /本场抖音昵称/ })).toBeVisible();
    expect(live.getByRole("link", { name: /候场平台昵称/ })).toBeVisible();
    await user.click(await screen.findByRole("button", { name: "系统正常" }));
    const components = screen.getByRole("dialog", { name: "系统状态" });
    expect(components).toBeVisible();
    expect(within(components).getByRole("link", { name: "查看异常与诊断" })).toHaveAttribute(
      "href",
      "/settings/health",
    );
    expect(components).not.toHaveTextContent(/最近检查|今日费用|北京时间/);
    expect(within(components).getByText("服务响应")).toBeVisible();
  });

  it("监控接口失败时保留近期直播并允许单独重试，恢复无开播时收起直播区", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/live-monitors", () => new HttpResponse(null, { status: 503 }), {
        once: true,
      }),
      http.get("*/api/v1/live-sessions", () =>
        HttpResponse.json({ items: [archived], next_cursor: null }),
      ),
    );
    render(<App />);
    const live = within(await screen.findByRole("region", { name: "正在直播" }));
    expect(await live.findByRole("alert")).toHaveTextContent("暂时无法读取直播监控");
    const history = await screen.findByRole("link", { name: /B站历史分析/ });
    expect(history).toHaveTextContent("平台昵称未获取");
    expect(history).not.toHaveTextContent("历史博主");
    await user.click(live.getByRole("button", { name: "重试直播监控" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "正在直播" })).toBeNull());
  });

  it("总览近期直播支持翻页，切换平台返回第一页", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/live-sessions", ({ request }) => {
        const params = new URL(request.url).searchParams;
        const cursor = params.get("cursor");
        return HttpResponse.json(
          cursor
            ? {
                total_count: 26,
                items: [
                  {
                    ...active,
                    creator_name: "旧记录",
                    platform_nickname: "旧场次平台昵称",
                    creator_id: "3",
                    started_at: null,
                    detected_at: "2026-12-16T00:00:00Z",
                    session_state: "CLOSED",
                    ended_at: "2026-12-16T01:00:00Z",
                  },
                ],
                next_cursor: null,
              }
            : {
                items: [
                  {
                    ...archived,
                    platform_nickname: "历史B站昵称",
                    recording_state: "FAILED",
                    recording_stop_reason: "FAILURE",
                    ai_state: "FAILED",
                  },
                ],
                total_count: 26,
                next_cursor: "next",
              },
        );
      }),
    );
    render(<App />);
    const overview = within(await screen.findByTestId("overview-page"));
    expect(await overview.findByRole("link", { name: /历史B站昵称/ })).toBeVisible();
    expect(overview.getByRole("navigation", { name: "分页" })).toHaveTextContent(
      "共 26 条 · 第 1 / 2 页",
    );
    await user.click(overview.getByRole("button", { name: "下一页" }));
    expect(await overview.findByRole("link", { name: /旧场次平台昵称/ })).toBeVisible();
    expect(overview.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 2 / 2 页");
    await user.click(overview.getByRole("button", { name: "B站" }));
    const matched = await overview.findByRole("link", { name: /历史B站昵称/ });
    expect(overview.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 1 / 2 页");
    expect(matched).toHaveTextContent("已结束 · 录制失败");
    expect(matched).not.toHaveTextContent("AI 处理失败");
    expect(matched).toHaveTextContent("2026/12/17 23:59 - 18 00:01");
    expect(overview.queryByRole("link", { name: /旧场次平台昵称/ })).toBeNull();
    expect(overview.queryByRole("button", { name: /刷新/ })).toBeNull();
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

    await user.click(
      within(screen.getByRole("group", { name: "状态筛选" })).getByRole("button", {
        name: "进行中",
      }),
    );
    await waitFor(() => {
      expect(window.location.search).toBe("?state=active");
    });

    first.unmount();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "任务中心" })).toBeVisible();
    expect(
      within(screen.getByRole("group", { name: "状态筛选" })).getByRole("button", {
        name: "进行中",
      }),
    ).toHaveAttribute("aria-pressed", "true");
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
    const id = "7d2a934a-1234";
    const secondId = "42f4eca7-5678";
    server.use(
      http.get("*/api/v1/creators/:id", ({ params }) =>
        HttpResponse.json({
          id: params.id,
          name: params.id === id ? "海风研究" : "晨星观察",
          active: true,
          live_platform: null,
          created_at: "2026-12-15T00:00:00Z",
          revision: 1,
        }),
      ),
      http.get("*/api/v1/creators/:id/accounts", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
      http.get("*/api/v1/tasks/:id", ({ params }) =>
        HttpResponse.json({ ...taskFixture, id: params.id, kind: "ai.fake" }),
      ),
    );
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/creators/" + id, title: "博主管理 · 7d2a934a…" },
        { path: "/creators/" + secondId, title: "博主档案 · 42f4eca7…" },
        { path: "/tasks/ec5efd6b-1234", title: "任务中心 · ec5efd6b…" },
        { path: "/tasks/102cc57f-5678", title: "任务中心 · 102cc57f…" },
      ],
    });
    render(<App />);
    const creatorTab = await screen.findByRole("tab", { name: "博主详情 · 海风研究 · #7d2a934a" });
    expect(creatorTab.textContent).toBe("博主详情 · 海风研究");
    expect(creatorTab.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    expect(creatorTab).toHaveAttribute("title", expect.stringContaining("#7d2a934a"));
    const second = await screen.findByRole("tab", { name: "博主详情 · 晨星观察 · #42f4eca7" });
    expect(second.textContent).toBe("博主详情 · 晨星观察");
    expect(second.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    const task = await screen.findByRole("tab", { name: "任务详情 · AI 模拟任务 · #ec5efd6b" });
    const secondTask = await screen.findByRole("tab", {
      name: "任务详情 · AI 模拟任务 · #102cc57f",
    });
    expect(task.textContent).toBe("任务详情 · AI 模拟任务");
    expect(secondTask.textContent).toBe("任务详情 · AI 模拟任务");
    expect(task.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    await user.click(
      screen.getByRole("button", { name: "关闭 任务详情 · AI 模拟任务 · #ec5efd6b" }),
    );
    expect(task).not.toBeInTheDocument();
    expect(secondTask).toBeVisible();
    expect(creatorTab).toBeVisible();
    await user.click(screen.getByRole("button", { name: "关闭 博主详情 · 海风研究 · #7d2a934a" }));
    expect(creatorTab).not.toBeInTheDocument();
    expect(second).toBeVisible();
  });

  it("恢复多场直播标签时按场次读取标题，历史缺失时显示平台和场次时间", async () => {
    const user = userEvent.setup();
    const old = { ...archived, platform_nickname: "历史平台昵称", title: null, started_at: null };
    server.use(
      http.get("*/api/v1/live-sessions/" + active.id, () => HttpResponse.json(active)),
      http.get("*/api/v1/live-sessions/" + old.id, () => HttpResponse.json(old)),
    );
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/live/" + active.id, title: "直播详情" },
        { path: "/live/" + old.id, title: "直播详情" },
      ],
    });
    render(<App />);
    const current = await screen.findByRole("tab", { name: /抖音实时分析.*开播账号.*抖音/ });
    const historical = await screen.findByRole("tab", {
      name: /B站 12\/17 23:59.*历史平台昵称.*2026\/12\/17 23:59/,
    });
    expect(current.textContent).toBe("开播账号 12/18 07:58");
    expect(historical.textContent).toBe("历史平台昵称 12/17 23:59");
    expect(current.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    expect(historical.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    expect(historical).toHaveAttribute("title", expect.stringContaining("#archived"));
    await user.click(screen.getByRole("button", { name: /关闭 直播详情 · 抖音实时分析/ }));
    expect(current).not.toBeInTheDocument();
    expect(historical).toBeVisible();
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
    ).toEqual(["关闭当前", "关闭其它", "关闭右侧", "固定标签", "关闭全部", "重新打开关闭的标签"]);
    expect(within(menu).getByRole("menuitem", { name: "关闭当前" })).toHaveFocus();

    fireEvent.keyDown(menu, { key: "Escape" });
    await waitFor(() => {
      expect(screen.queryByRole("menu", { name: "标签页操作" })).not.toBeInTheDocument();
      expect(tab).toHaveFocus();
    });
  });

  it("关闭后立即重开标签菜单，上一帧的回焦不能抢走菜单键盘焦点", async () => {
    window.history.replaceState({}, "", "/contents");
    render(<App />);
    const tab = await screen.findByRole("tab", { name: "内容中心" });
    fireEvent.keyDown(tab, { key: "F10", shiftKey: true });
    const menu = await screen.findByRole("menu", { name: "标签页操作" });
    const frames: FrameRequestCallback[] = [];
    const raf = vi
      .spyOn(window, "requestAnimationFrame")
      .mockImplementation((fn) => frames.push(fn));
    try {
      fireEvent.keyDown(menu, { key: "Escape" });
      fireEvent.keyDown(tab, { key: "F10", shiftKey: true });
      const first = screen.getByRole("menuitem", { name: "关闭当前" });
      fireEvent.keyDown(first, { key: "End" });
      const end = screen.getByRole("menuitem", { name: "关闭全部" });
      expect(end).toHaveFocus();
      expect(frames.length).toBeGreaterThan(0);
      act(() => {
        for (const run of frames.splice(0)) run(performance.now());
      });
      expect(end).toHaveFocus();
    } finally {
      raf.mockRestore();
    }
  });

  it("关闭右侧可取消，放弃后恢复任务来源和焦点，保留左侧草稿，离开会话清空记录", async () => {
    const user = userEvent.setup();
    const source = "/tasks?state=SUCCESS";
    const draft = { values: { "prompt-editor": JSON.stringify({ body: "不复活" }) } };
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/glossary", title: "词库工程" },
        { path: "/contents", title: "内容中心" },
        { path: "/prompts", title: "提示词工程" },
        { path: source, title: "任务中心" },
      ],
      viewStates: {
        "/prompts": draft,
        "/glossary": { values: { "glossary-copy": '{"dirty":true}' } },
      },
    });
    window.history.replaceState({}, "", source);
    const app = render(<App />);
    const from = await screen.findByRole("tab", { name: "内容中心" });
    const closeRight = async () => {
      fireEvent.contextMenu(from);
      await user.click(screen.getByRole("menuitem", { name: "关闭右侧" }));
    };
    await closeRight();
    await user.click(screen.getByRole("button", { name: "取消关闭" }));
    expect(useLayoutStore.getState().closedPaths).toEqual([]);
    expect(useLayoutStore.getState().viewStates["/prompts"]).toEqual(draft);
    await closeRight();
    await user.click(screen.getByRole("button", { name: "放弃并关闭" }));
    expect(window.location.pathname).toBe("/contents");
    expect(useLayoutStore.getState().closedPaths).toEqual([source, "/prompts"]);
    expect(useLayoutStore.getState().viewStates["/prompts"]?.values["prompt-editor"]).toBe("null");
    expect(useLayoutStore.getState().viewStates["/glossary"]?.values["glossary-copy"]).toBe(
      '{"dirty":true}',
    );
    await user.click(screen.getByRole("button", { name: "重新打开关闭的标签" }));
    expect(window.location.pathname + window.location.search).toBe(source);
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "任务中心", selected: true })).toHaveFocus(),
    );
    expect(useLayoutStore.getState().closedPaths).toEqual(["/prompts"]);
    app.unmount();
    expect(useLayoutStore.getState().closedPaths).toEqual([]);
  });

  it.each(["关闭按钮", "右键菜单", "Delete"])(
    "%s 关闭当前标签后回到最近访问的标签并保留查询参数",
    async (method) => {
      const user = userEvent.setup();
      useLayoutStore.setState({
        tabs: [
          { path: "/", title: "总览" },
          { path: "/tasks?state=SUCCESS", title: "任务中心" },
          { path: "/contents", title: "内容中心" },
          { path: "/live", title: "直播中心" },
        ],
      });
      window.history.replaceState({}, "", "/tasks?state=SUCCESS");
      render(<App />);
      const tabs = within(await screen.findByRole("tablist", { name: "应用标签页" }));
      await user.click(tabs.getByRole("tab", { name: "内容中心" }));
      await waitFor(() => expect(window.location.pathname).toBe("/contents"));
      const current = tabs.getByRole("tab", { name: "内容中心" });
      if (method === "关闭按钮") {
        await user.click(tabs.getByRole("button", { name: "关闭 内容中心" }));
      } else if (method === "右键菜单") {
        fireEvent.contextMenu(current);
        await user.click(screen.getByRole("menuitem", { name: "关闭当前" }));
      } else {
        current.focus();
        await user.keyboard("{Delete}");
      }

      expect(current).not.toBeInTheDocument();
      expect(window.location.pathname + window.location.search).toBe("/tasks?state=SUCCESS");
      const previous = tabs.getByRole("tab", { name: "任务中心", selected: true });
      await waitFor(() => expect(previous).toHaveFocus());
    },
  );

  it("切换标签后立即按 Delete 也能关闭刚选中的标签", async () => {
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/contents", title: "内容中心" },
        { path: "/views", title: "观点追踪" },
      ],
    });
    window.history.replaceState({}, "", "/contents");
    render(<App />);
    const target = await screen.findByRole("tab", { name: "观点追踪" });
    act(() => {
      fireEvent.click(target);
      fireEvent.keyDown(target, { key: "Delete" });
    });
    expect(window.location.pathname).toBe("/contents");
    expect(screen.queryByRole("tab", { name: "观点追踪" })).not.toBeInTheDocument();
  });

  it("关闭当前标签优先回最近访问，历史为空时选最后一个，最后才回总览", async () => {
    const user = userEvent.setup();
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/contents", title: "内容中心" },
        { path: "/tasks", title: "任务中心" },
        { path: "/live", title: "直播中心" },
        { path: "/reports", title: "报告中心" },
      ],
    });
    window.history.replaceState({}, "", "/contents");
    render(<App />);
    const tabs = within(await screen.findByRole("tablist", { name: "应用标签页" }));
    await user.click(tabs.getByRole("tab", { name: "直播中心" }));
    await waitFor(() => expect(window.location.pathname).toBe("/live"));
    await user.click(tabs.getByRole("tab", { name: "任务中心" }));
    await waitFor(() => expect(window.location.pathname).toBe("/tasks"));
    await user.click(tabs.getByRole("button", { name: "关闭 任务中心" }));
    expect(window.location.pathname).toBe("/live");

    await user.click(tabs.getByRole("button", { name: "关闭 内容中心" }));
    expect(window.location.pathname).toBe("/live");
    await user.click(tabs.getByRole("button", { name: "关闭 直播中心" }));
    expect(window.location.pathname).toBe("/reports");
    await user.click(tabs.getByRole("button", { name: "关闭 报告中心" }));
    expect(window.location.pathname).toBe("/");
    expect(tabs.getAllByRole("tab")).toHaveLength(1);
  });

  it("从当前标签打开新页面时把新标签插在它的后面", async () => {
    const user = userEvent.setup();
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/contents", title: "内容中心" },
        { path: "/tasks", title: "任务中心" },
        { path: "/live", title: "直播中心" },
      ],
    });
    window.history.replaceState({}, "", "/contents");
    render(<App />);
    const nav = within(await screen.findByRole("navigation", { name: "主导航" }));
    const tabs = within(screen.getByRole("tablist", { name: "应用标签页" }));
    const names = () => tabs.getAllByRole("tab").map((tab) => tab.textContent);

    expect(screen.queryByText("导入链接")).toBeNull();
    await user.click(nav.getByRole("button", { name: "显示规划中页面" }));
    expect(screen.getByTitle("链接导入尚未接入")).toBeDisabled();
    await user.click(nav.getByRole("button", { name: "财经情报" }));
    await user.click(nav.getByRole("button", { name: "情报中心" }));
    await waitFor(() => expect(window.location.pathname).toBe("/intelligence"));
    expect(names()).toEqual(["总览", "内容中心", "情报中心", "任务中心", "直播中心"]);

    await user.click(nav.getByRole("button", { name: "观点追踪" }));
    await waitFor(() => expect(window.location.pathname).toBe("/views"));
    expect(names()).toEqual(["总览", "内容中心", "情报中心", "观点追踪", "任务中心", "直播中心"]);
  });

  it("状态栏任务和今日费用进入对应页面", async () => {
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "总览" })).toBeVisible();
    await user.click(await screen.findByRole("link", { name: /任务/, hidden: true }));
    expect(await screen.findByRole("heading", { name: "任务中心" })).toBeVisible();
    expect(window.location.pathname).toBe("/tasks");
    await user.click(screen.getByRole("link", { name: /今日费用/, hidden: true }));
    await waitFor(() => expect(window.location.pathname).toBe("/settings/billing"));
    expect(await screen.findByRole("tab", { name: "系统设置" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("系统设置重定向后只保留一个完整的中文标签", async () => {
    const user = userEvent.setup();
    window.history.replaceState({}, "", "/contents");
    render(<App />);
    await screen.findByRole("heading", { name: "内容中心" });
    const nav = within(screen.getByRole("navigation", { name: "主导航" }));
    await user.click(nav.getByRole("button", { name: "系统设置" }));
    await waitFor(() => expect(window.location.pathname).toBe("/settings/status"));
    const tabs = within(screen.getByRole("tablist", { name: "应用标签页" }));
    expect(tabs.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "总览",
      "内容中心",
      "系统设置",
    ]);
    const settings = tabs.getByRole("tab", { name: "系统设置" });
    expect(settings).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByText("导入链接")).toBeNull();
    await user.click(nav.getByRole("button", { name: "显示规划中页面" }));
    expect(screen.getByTitle("链接导入尚未接入")).toBeDisabled();
    await user.click(nav.getByRole("button", { name: "内容中心" }));
    await user.click(nav.getByRole("button", { name: "系统设置" }));
    expect(tabs.getAllByRole("tab")).toHaveLength(3);
    expect(settings).toHaveAttribute("aria-selected", "true");
  });

  it("拖动和键盘调整标签顺序，首页固定且当前页面不切换", async () => {
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: "/contents", title: "内容中心" },
        { path: "/tasks", title: "任务中心" },
        { path: "/live", title: "直播中心" },
      ],
    });
    window.history.replaceState({}, "", "/contents");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "内容中心" })).toBeVisible();
    const list = screen.getByRole("tablist", { name: "应用标签页" });
    const order = () =>
      within(list)
        .getAllByRole("tab")
        .map((tab) => tab.textContent);
    const home = within(list).getByRole("tab", { name: "总览" });
    const contents = within(list).getByRole("tab", { name: "内容中心" });
    const tasks = within(list).getByRole("tab", { name: "任务中心" });
    const live = within(list).getByRole("tab", { name: "直播中心" });
    expect(home).toHaveAttribute("draggable", "false");
    expect(live).toHaveAttribute("draggable", "true");

    const transfer = { effectAllowed: "", dropEffect: "", setData: () => undefined };
    const rect = {
      left: 100,
      right: 200,
      width: 100,
      top: 0,
      bottom: 36,
      height: 36,
      x: 100,
      y: 0,
      toJSON: () => ({}),
    };
    const drag = (source: HTMLElement, target: HTMLElement, clientX: number) => {
      const wrapper = target.closest("[data-sort-tab]");
      if (!wrapper) throw new Error("找不到标签容器");
      Object.defineProperty(wrapper, "getBoundingClientRect", {
        configurable: true,
        value: () => rect,
      });
      fireEvent.dragStart(source, { dataTransfer: transfer });
      for (const type of ["dragover", "drop"]) {
        const event = new MouseEvent(type, { bubbles: true, cancelable: true, clientX });
        Object.defineProperty(event, "dataTransfer", { value: transfer });
        fireEvent(target, event);
      }
      fireEvent.dragEnd(source, { dataTransfer: transfer });
    };
    drag(live, contents, 120);
    expect(order()).toEqual(["总览", "直播中心", "内容中心", "任务中心"]);
    drag(live, tasks, 180);
    expect(order()).toEqual(["总览", "内容中心", "任务中心", "直播中心"]);
    drag(live, home, 120);
    expect(order()).toEqual(["总览", "内容中心", "任务中心", "直播中心"]);
    fireEvent.keyDown(contents, { key: "ArrowRight", shiftKey: true });
    expect(order()).toEqual(["总览", "任务中心", "内容中心", "直播中心"]);
    expect(contents).toHaveAttribute("aria-selected", "true");
    expect(window.location.pathname).toBe("/contents");
    await waitFor(() => expect(contents).toHaveFocus());
    expect(await screen.findByRole("heading", { name: "内容中心" })).toBeVisible();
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
      http.post("*/api/v1/credentials/bilibili/recheck", ({ request }) => {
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
      http.post("*/api/v1/credentials/bilibili/recheck", ({ request }) => {
        expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
        expect(request.headers.get("Idempotency-Key")).toBeTruthy();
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
    expect(within(panel).getByRole("link", { name: "查看平台授权与监控范围" })).toHaveAttribute(
      "href",
      "/settings/platforms",
    );
    await user.click(within(panel).getByRole("button", { name: "检查连接" }));
    expect(await within(panel).findByText("连接已确认")).toBeVisible();
    expect(calls).toBe(1);
  });

  it("授权结果缺少一个平台时，窄屏盾牌与桌面都提示状态未知", async () => {
    server.use(
      http.get("*/api/v1/fake/credentials", () =>
        HttpResponse.json({
          ...credentialPageFixture,
          items: credentialPageFixture.items.slice(0, 1),
        }),
      ),
    );
    render(<App />);
    const trigger = await screen.findByRole("button", {
      name: "模拟平台授权：B站已授权，抖音状态未知",
    });
    expect(within(trigger).getByText("状态未知")).toHaveClass("text-warning");
    expect(trigger.querySelector(".lucide-shield-alert")).toHaveClass("text-warning");
    expect(within(trigger).getByText("1")).toBeInTheDocument();
    await userEvent.click(trigger);
    expect(await screen.findByText("抖音授权状态未知，请稍后再查看。")).toBeVisible();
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

    expect(await screen.findByRole("button", { name: "检查中" })).toBeVisible();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(credentialRequests).toBe(0);

    releaseHealth();
    await waitFor(() => {
      expect(credentialRequests).toBeGreaterThan(0);
    });
  });

  it("总览日期范围按 Asia/Shanghai 转成半开 UTC 区间并交给服务端", async () => {
    const requests: URL[] = [];
    server.use(
      http.get("*/api/v1/live-sessions", ({ request }) => {
        const url = new URL(request.url);
        requests.push(url);
        return HttpResponse.json({
          items: url.searchParams.has("to") ? [{ ...archived, title: "范围内复盘" }] : [],
          next_cursor: null,
        });
      }),
    );
    render(<App />);
    const user = userEvent.setup();
    const trigger = await screen.findByRole("button", { name: /日期范围筛选/ });
    await user.click(trigger);
    const from = await screen.findByLabelText("开始日期", {}, { timeout: 4000 });
    fireEvent.change(from, { target: { value: "2026-12-17" } });
    fireEvent.change(screen.getByLabelText("结束日期"), { target: { value: "2026-12-17" } });
    expect(requests.some((url) => url.searchParams.has("from"))).toBe(false);
    await user.click(screen.getByRole("button", { name: "应用" }));
    await waitFor(() => {
      expect(
        requests.some(
          (url) =>
            url.searchParams.get("from") === "2026-12-16T16:00:00.000Z" &&
            url.searchParams.get("to") === "2026-12-17T16:00:00.000Z",
        ),
      ).toBe(true);
    });
    expect(await screen.findByRole("link", { name: /范围内复盘/ })).toBeVisible();
    await user.click(trigger);
    fireEvent.change(screen.getByLabelText("开始日期"), { target: { value: "2026-12-18" } });
    expect(screen.getByRole("alert")).toHaveTextContent("开始日期晚于结束日期");
    expect(screen.getByRole("button", { name: "应用" })).toBeDisabled();
    await user.keyboard("{Escape}");
    expect(trigger).toHaveTextContent("2026-12-17");
    expect(trigger).not.toHaveTextContent("2026-12-18");
    await user.click(screen.getByRole("button", { name: "清空日期范围" }));
    expect(trigger).toHaveTextContent("开始日期");
  });

  it("从总览查看全部后可搜索未加载的历史直播", async () => {
    const queries: string[] = [];
    server.use(
      http.get("*/api/v1/live-sessions", ({ request }) => {
        const q = new URL(request.url).searchParams.get("q") ?? "";
        if (q) queries.push(q);
        return HttpResponse.json({
          items:
            q === "远端年度"
              ? [{ ...archived, title: "远端年度复盘", creator_name: "远端博主" }]
              : [],
          next_cursor: null,
        });
      }),
    );
    render(<App />);
    const overview = within(await screen.findByTestId("overview-page"));
    await userEvent.click(
      within(overview.getByRole("region", { name: "近期直播" })).getByRole("link", {
        name: "全部直播",
      }),
    );
    await userEvent.type(await screen.findByLabelText("搜索直播记录"), "远端年度");
    await waitFor(() => expect(queries).toContain("远端年度"));
    expect(await screen.findByRole("link", { name: /远端年度复盘/ })).toBeVisible();
  });

  it("连续滚动后立即切换和刷新，两个标签分别写回最后一次位置", async () => {
    render(<App />);
    await screen.findByTestId("overview-page");
    const workspace = screen.getByRole("tabpanel");
    workspace.scrollTop = 470;
    fireEvent.scroll(workspace);
    const nav = within(screen.getByRole("navigation", { name: "主导航" }));
    fireEvent.click(nav.getByRole("button", { name: "任务中心" }));
    await screen.findByTestId("tasks-page");
    workspace.scrollTop = 126;
    fireEvent.scroll(workspace);
    window.dispatchEvent(new Event("pagehide"));
    expect(useLayoutStore.getState().viewStates["/"]?.scrollTop).toBe(470);
    expect(useLayoutStore.getState().viewStates["/tasks"]?.scrollTop).toBe(126);
  });

  it("切换标签页恢复总览和任务筛选以及工作区滚动位置", async () => {
    const user = userEvent.setup();
    render(<App />);
    const overview = within(await screen.findByTestId("overview-page"));
    await user.click(overview.getByRole("button", { name: "B站" }));
    const workspace = document.getElementById("app-workspace");
    if (!workspace) throw new Error("缺少工作区滚动容器");
    workspace.scrollTop = 460;
    fireEvent.scroll(workspace);
    await waitFor(() => expect(useLayoutStore.getState().viewStates["/"]?.scrollTop).toBe(460));

    const nav = within(screen.getByRole("navigation", { name: "主导航" }));
    await user.click(nav.getByRole("button", { name: "任务中心" }));
    const tasks = within(await screen.findByTestId("tasks-page"));
    await user.type(tasks.getByLabelText("搜索任务"), "Fake");
    expect(useLayoutStore.getState().viewStates["/tasks"]?.values["tasks.search"]).toBe(
      JSON.stringify("Fake"),
    );

    await user.click(nav.getByRole("button", { name: "总览" }));
    expect(await screen.findByTestId("overview-page")).toBeVisible();
    expect(screen.getByRole("button", { name: "B站" })).toHaveAttribute("aria-pressed", "true");
    expect(document.getElementById("app-workspace")?.scrollTop).toBe(460);

    await user.click(nav.getByRole("button", { name: "任务中心" }));
    expect(await screen.findByLabelText("搜索任务")).toHaveValue("Fake");
  });

  it("画中画播放中的直播详情切换应用标签后保持挂载，退出画中画或关闭标签后释放", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("*/api/v1/live-sessions/" + active.id, () => HttpResponse.json(active)),
      http.get("*/api/v1/live-sessions/" + active.id + "/playback", () =>
        HttpResponse.json({
          session_id: active.id,
          items: [],
          live: { run_id: "run-pip", start_ms: 0, end_ms: 80_000 },
        }),
      ),
      http.get("*/api/v1/contents/" + active.content_id + "/transcript", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
      http.get(
        "*/api/v1/contents/" + active.content_id + "/timeline",
        () => new HttpResponse(null, { status: 204 }),
      ),
    );
    const support = vi.spyOn(HTMLMediaElement.prototype, "canPlayType").mockReturnValue("probably");
    let currentPicture: Element | null = null;
    const keys = ["pictureInPictureElement", "exitPictureInPicture"];
    const previous = keys.map((key) => Object.getOwnPropertyDescriptor(document, key));
    const exitPicture = vi.fn(() => {
      const video = currentPicture;
      currentPicture = null;
      if (video) fireEvent(video, new Event("leavepictureinpicture"));
      return Promise.resolve();
    });
    const enterPicture = (video: Element) => {
      currentPicture = video;
      fireEvent(video, new Event("enterpictureinpicture"));
    };
    const leavePicture = (video: Element) => {
      if (currentPicture === video) currentPicture = null;
      fireEvent(video, new Event("leavepictureinpicture"));
    };
    try {
      Object.defineProperty(document, "pictureInPictureElement", {
        configurable: true,
        get: () => currentPicture,
      });
      Object.defineProperty(document, "exitPictureInPicture", {
        configurable: true,
        value: exitPicture,
      });
      window.history.replaceState({}, "", "/live/" + active.id);
      render(<App />);
      const original = await screen.findByLabelText("录像播放器");
      enterPicture(original);

      const nav = within(screen.getByRole("navigation", { name: "主导航" }));
      await user.click(nav.getByRole("button", { name: "任务中心" }));
      expect(await screen.findByTestId("tasks-page")).toBeVisible();
      expect(original.isConnected).toBe(true);
      expect(original.closest('[data-pip-outlet="background"]')).toHaveAttribute(
        "aria-hidden",
        "true",
      );
      expect(screen.queryByRole("region", { name: "媒体回放" })).toBeNull();
      expect(original).toHaveProperty("muted", true);
      fireEvent.keyDown(window, { key: "m" });
      expect(original).toHaveProperty("muted", true);
      expect(window.localStorage.getItem("finintel.live.muted")).toBeNull();

      await user.click(screen.getByRole("tab", { name: /直播详情/ }));
      expect(await screen.findByLabelText("录像播放器")).toBe(original);
      expect(original.closest('[data-pip-outlet="active"]')).toBeInTheDocument();
      await user.click(nav.getByRole("button", { name: "任务中心" }));
      expect(await screen.findByTestId("tasks-page")).toBeVisible();
      expect(original.isConnected).toBe(true);

      // 播放中的返回标签页／最小化通过 leavepictureinpicture 返回，并激活原直播详情。
      Object.defineProperty(original, "paused", { configurable: true, value: false });
      leavePicture(original);
      await waitFor(() => expect(window.location.pathname).toBe("/live/" + active.id));
      await waitFor(() =>
        expect(screen.getByRole("tab", { name: /直播详情/ })).toHaveAttribute(
          "aria-selected",
          "true",
        ),
      );
      expect(original.isConnected).toBe(true);
      expect(original.closest('[data-pip-outlet="active"]')).toBeInTheDocument();

      enterPicture(original);
      await user.click(nav.getByRole("button", { name: "任务中心" }));
      expect(await screen.findByTestId("tasks-page")).toBeVisible();
      leavePicture(original);
      await waitFor(() => expect(window.location.pathname).toBe("/live/" + active.id));
      expect(original.isConnected).toBe(true);

      // 点击关闭按钮会暂停视频，此时只释放离屏页面，不切换标签。
      enterPicture(original);
      await user.click(nav.getByRole("button", { name: "任务中心" }));
      expect(await screen.findByTestId("tasks-page")).toBeVisible();
      Object.defineProperty(original, "paused", { configurable: true, value: true });
      leavePicture(original);
      await waitFor(() => expect(original.isConnected).toBe(false));
      expect(screen.getByTestId("tasks-page")).toBeVisible();

      await user.click(screen.getByRole("tab", { name: /直播详情/ }));
      const revived = await screen.findByLabelText("录像播放器");
      expect(revived).not.toBe(original);
      enterPicture(revived);
      await user.click(nav.getByRole("button", { name: "任务中心" }));
      expect(await screen.findByTestId("tasks-page")).toBeVisible();
      expect(revived.isConnected).toBe(true);

      await user.click(screen.getByRole("button", { name: /关闭 直播详情/ }));
      await waitFor(() => expect(revived.isConnected).toBe(false));
      expect(exitPicture).toHaveBeenCalledOnce();
    } finally {
      support.mockRestore();
      keys.forEach((key, i) => {
        const descriptor = previous[i];
        if (descriptor) Object.defineProperty(document, key, descriptor);
        else Reflect.deleteProperty(document, key);
      });
    }
  });

  it("桌面直播详情的工作区出口继承可用高度", async () => {
    server.use(
      http.get("*/api/v1/live-sessions/" + active.id, () => HttpResponse.json(active)),
      http.get("*/api/v1/live-sessions/" + active.id + "/playback", () =>
        HttpResponse.json({ session_id: active.id, items: [] }),
      ),
      http.get("*/api/v1/contents/" + active.content_id + "/transcript", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
      http.get(
        "*/api/v1/contents/" + active.content_id + "/timeline",
        () => new HttpResponse(null, { status: 204 }),
      ),
    );
    window.history.replaceState({}, "", "/live/" + active.id);
    render(<App />);
    expect(await screen.findByText("暂无逐字稿")).toBeVisible();
    const detail = document.querySelector("section[data-live-detail]");
    expect(detail?.closest('[data-pip-outlet="active"]')).toHaveClass("@[51rem]/workspace:h-full");
  });

  it("全局搜索同时查询博主、直播和任务并跳转到详情标签", async () => {
    const user = userEvent.setup();
    const creatorId = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";
    server.use(
      http.get("*/api/v1/creators", ({ request }) => {
        const params = new URL(request.url).searchParams;
        const q = params.get("q");
        const next = params.get("cursor") === "search-next";
        return HttpResponse.json({
          items: q
            ? [
                {
                  id: next ? "dddddddd-dddd-4ddd-8ddd-dddddddddddd" : creatorId,
                  name: next ? "海风第二位博主" : "海风说财经",
                  active: true,
                  created_at: "2026-12-17T00:00:00Z",
                  revision: 1,
                },
              ]
            : [],
          accounts: [],
          next_cursor: q && !next ? "search-next" : null,
        });
      }),
      http.get("*/api/v1/live-sessions", ({ request }) => {
        const q = new URL(request.url).searchParams.get("q");
        return HttpResponse.json({
          items: q ? [{ ...archived, title: "海风年度直播", platform_nickname: "海风直播号" }] : [],
          next_cursor: null,
        });
      }),
      http.get("*/api/v1/tasks", ({ request }) => {
        const q = new URL(request.url).searchParams.get("q");
        return HttpResponse.json({
          items: q ? [{ ...taskFixture, kind: "ai.fake" }] : [taskFixture],
          next_cursor: null,
        });
      }),
    );
    render(<App />);
    await screen.findByRole("heading", { name: "总览" });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const dialog = await screen.findByRole("dialog", { name: "全局搜索" });
    expect(within(dialog).getByRole("button", { name: /系统设置/ })).toBeVisible();
    expect(within(dialog).queryByRole("button", { name: /上一页|下一页/ })).toBeNull();
    await user.type(within(dialog).getByLabelText("全局搜索关键词"), "海风");
    expect(await within(dialog).findByRole("button", { name: /海风说财经/ })).toBeVisible();
    expect(within(dialog).getByRole("button", { name: /海风年度直播/ })).toBeVisible();
    expect(within(dialog).getByRole("button", { name: /AI 模拟任务/ })).toBeVisible();
    const creatorResults = within(within(dialog).getByRole("region", { name: "博主" }));
    await user.click(creatorResults.getByRole("button", { name: "显示更多博主" }));
    expect(await creatorResults.findByRole("button", { name: /海风第二位博主/ })).toBeVisible();
    expect(creatorResults.getByRole("button", { name: /海风说财经/ })).toBeVisible();
    expect(within(dialog).getByRole("button", { name: /海风年度直播/ })).toBeVisible();
    expect(creatorResults.queryByRole("button", { name: "显示更多博主" })).toBeNull();
    await user.click(await creatorResults.findByRole("button", { name: /海风说财经/ }));
    await waitFor(() => expect(window.location.pathname).toBe("/creators/" + creatorId));
    expect(screen.queryByRole("dialog", { name: "全局搜索" })).toBeNull();
  });
});
