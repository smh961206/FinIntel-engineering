import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { App } from "../App";
import { navigationAvailable, navigationItems } from "./navigation";

// 等待路由的懒加载模块就绪，再核对页面标题及实际接入状态。
function pageHeading(name: string) {
  return screen.findByRole("heading", { level: 1, name }, { timeout: 5000 });
}

function expectGlobalStatus() {
  const banner = screen.getByRole("banner", { name: "全局工具栏" });
  expect(banner.querySelectorAll('a[href^="/notifications"]')).toHaveLength(1);
  expect(within(banner).getByRole("link", { name: /^通知中心，/ })).toHaveAttribute(
    "href",
    "/notifications",
  );
  expect(banner).not.toHaveTextContent(
    /业务正常|业务异常|上次核验|巡检中|系统正常|状态未知|服务异常/,
  );
  const footer = screen.getByRole("contentinfo", { name: "全局状态栏" });
  expect(footer).toContainElement(screen.getByTitle("查看系统状态"));
  expect(footer).not.toHaveTextContent(/本地服务正常|业务正常|上次核验/);
}

it.each(navigationItems)(
  "$title 的接入状态符合导航，一级页头包含图标、标题和说明入口",
  async ({ path, title, plannedDescription }) => {
    window.history.replaceState({}, "", path);
    render(<App />);
    const heading = await pageHeading(title);
    expectGlobalStatus();
    const main = within(screen.getByRole("main"));
    const placeholder = main.queryByRole("heading", { level: 2, name: "功能尚未接入" });
    expect(Boolean(placeholder)).toBe(!navigationAvailable(path));
    if (plannedDescription !== undefined) {
      expect(main.getByText(plannedDescription)).toBeVisible();
      const liveSource = path === "/contents" || path === "/reports";
      expect(
        main.getByRole("link", { name: liveSource ? "查看直播记录" : "前往总览" }),
      ).toHaveAttribute("href", liveSource ? "/live" : "/");
      expect(screen.getByRole("main")).not.toHaveTextContent(/M\d+|API|SSE|模拟|虚构/);
    }
    expect(main.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(heading.querySelector("svg[aria-hidden=true]")).toBeInTheDocument();
    const header = heading.closest("header");
    if (path === "/prompts") {
      expect(header).toContainElement(main.getByRole("button", { name: "使用帮助" }));
    } else {
      expect(header?.querySelector("p")?.textContent.trim()).toBeTruthy();
    }
    if (path === "/creators")
      expect(header).toContainElement(main.getByRole("button", { name: "添加博主" }));
    if (path === "/") {
      const feed = within(main.getByRole("region", { name: "近期直播" }));
      expect(feed.getByRole("link", { name: "全部直播" })).toHaveAttribute(
        "href",
        "/live?from=overview",
      );
      expect(main.queryByRole("searchbox")).toBeNull();
    }
  },
);

it.each([
  ["/intelligence/example", "情报详情"],
  ["/events/example", "情报事件详情"],
  ["/predictions/example", "预测详情"],
  ["/contents/duplicates", "重复审核"],
  ["/contents/example", "内容详情"],
  ["/research/example", "研究会话详情"],
  ["/reports/example", "报告详情"],
  ["/prompts/example", "提示词模板详情"],
])("%s 二级页面直接显示标题，页头没有返回行", async (path, title) => {
  window.history.replaceState({}, "", path);
  render(<App />);
  const heading = await pageHeading(title);
  expectGlobalStatus();
  expect(screen.getByRole("main")).not.toHaveTextContent(/M\d+|伪造详情|模拟统计/);
  const header = heading.closest("header");
  expect(header?.firstElementChild).toContainElement(heading);
  expect(within(screen.getByRole("main")).queryByRole("link", { name: /^返回/ })).toBeNull();
});

it("无法识别的详情路径保留全局导航，无页内返回按钮", async () => {
  window.history.replaceState({}, "", "/contents/example/invalid");
  render(<App />);
  expect(await screen.findByRole("heading", { name: "页面不存在" })).toBeVisible();
  expectGlobalStatus();
  expect(within(screen.getByRole("main")).queryByRole("link", { name: /^返回/ })).toBeNull();
  expect(screen.getByRole("tab", { name: "总览" })).toBeVisible();
});
