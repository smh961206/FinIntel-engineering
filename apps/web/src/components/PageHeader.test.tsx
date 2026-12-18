import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { App } from "../App";
import { navigationItems } from "./navigation";

it.each([...navigationItems, { path: "/notifications", title: "通知中心" }])(
  "$title 使用带图标、标题和介绍的一级页头",
  async ({ path, title }) => {
    window.history.replaceState({}, "", path);
    render(<App />);
    const heading = await screen.findByRole("heading", { level: 1, name: title });
    const main = within(screen.getByRole("main"));
    expect(main.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(heading.querySelector("svg[aria-hidden=true]")).toBeInTheDocument();
    const header = heading.closest("header");
    expect(header?.querySelector("p")?.textContent.trim()).toBeTruthy();
    if (path === "/creators")
      expect(header).toContainElement(main.getByRole("button", { name: "添加博主" }));
    if (path === "/") {
      const tasks = within(main.getByRole("region", { name: "任务动态" }));
      const link = tasks.getByRole("link", { name: "任务中心" });
      expect(link).toHaveAttribute("href", "/tasks");
      expect(header).not.toContainElement(link);
      expect(tasks.getByRole("group", { name: "筛选任务" })).toBeVisible();
    }
  },
);

it.each([
  ["/events/example", "情报事件详情", "/intelligence", "情报中心"],
  ["/predictions/example", "预测详情", "/views", "观点追踪"],
  ["/contents/duplicates", "重复审核", "/contents", "内容中心"],
])("%s 返回所属模块，返回行独立于标题", async (path, title, parent, label) => {
  window.history.replaceState({}, "", path);
  render(<App />);
  const heading = await screen.findByRole("heading", { level: 1, name: title });
  const back = screen.getByRole("link", { name: "返回" + label });
  expect(back).toHaveAttribute("href", parent);
  expect(heading.closest("header")?.firstElementChild).toBe(back.parentElement);
  expect(back.parentElement).not.toContainElement(heading);
});
