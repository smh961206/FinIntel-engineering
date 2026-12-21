import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { App } from "../App";
import { navigationItems } from "./navigation";

it.each([...navigationItems, { path: "/notifications", title: "通知中心" }])(
  "$title 使用带图标、标题和说明入口的一级页头",
  async ({ path, title }) => {
    window.history.replaceState({}, "", path);
    render(<App />);
    const heading = await screen.findByRole("heading", { level: 1, name: title });
    const main = within(screen.getByRole("main"));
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
      expect(feed.getByRole("link", { name: "查看全部" })).toHaveAttribute("href", "/live");
      expect(main.getByRole("searchbox", { name: "搜索总览" })).toBeVisible();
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
  const heading = await screen.findByRole("heading", { level: 1, name: title });
  const header = heading.closest("header");
  expect(header?.firstElementChild).toContainElement(heading);
  expect(within(screen.getByRole("main")).queryByRole("link", { name: /^返回/ })).toBeNull();
});

it("无法识别的详情路径保留全局导航，无页内返回按钮", async () => {
  window.history.replaceState({}, "", "/contents/example/invalid");
  render(<App />);
  expect(await screen.findByRole("heading", { name: "页面不存在" })).toBeVisible();
  expect(within(screen.getByRole("main")).queryByRole("link", { name: /^返回/ })).toBeNull();
  expect(screen.getByRole("tab", { name: "总览" })).toBeVisible();
});
