import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";
import { server } from "../test/server";

async function openSearch() {
  await screen.findByRole("button", { name: "搜索或跳转" });
  fireEvent.keyDown(window, { ctrlKey: true, key: "k" });
  const palette = within(await screen.findByRole("dialog", { name: "全局搜索" }));
  const input = palette.getByLabelText("全局搜索关键词");
  await waitFor(() => expect(input).toHaveFocus());
  return { palette, input };
}

it("用日常说法查账单，键盘直达目标分区并复用设置标签", async () => {
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/settings/providers");
  render(<App />);
  await screen.findByRole("navigation", { name: "设置分区" });
  const { palette, input } = await openSearch();
  await user.type(input, "账单");
  fireEvent.keyDown(input, { key: "Enter", isComposing: true });
  expect(input).toHaveFocus();
  await user.keyboard("{ArrowDown}");
  expect(palette.getByRole("button", { name: /用量与费用/ })).toHaveFocus();
  await user.keyboard("{Enter}");
  await waitFor(() => expect(window.location.pathname).toBe("/settings/billing"));
  expect(screen.getAllByRole("tab", { name: "系统设置" })).toHaveLength(1);
});

it("全局搜索可清空再关闭，失败只重试出错的范围", async () => {
  useLayoutStore.setState({ showPlanned: true });
  let pages = 0;
  let fail = true;
  server.use(
    http.get("*/api/v1/creators", ({ request }) => {
      if (new URL(request.url).searchParams.has("q") && fail)
        return new HttpResponse(null, { status: 503 });
      return HttpResponse.json({ items: [], accounts: [], next_cursor: null });
    }),
    http.get("*/api/v1/tasks", ({ request }) => {
      if (new URL(request.url).searchParams.has("q")) pages++;
      return HttpResponse.json({ items: [], next_cursor: null });
    }),
  );
  const user = userEvent.setup();
  render(<App />);
  const { palette, input } = await openSearch();
  await user.type(input, "报告中心");
  const retry = await palette.findByRole("button", { name: "重试博主搜索" });
  expect(palette.getByRole("button", { name: /报告中心/ })).toBeVisible();
  fail = false;
  await user.click(retry);
  await waitFor(() => expect(palette.queryByText("博主搜索暂不可用")).toBeNull());
  expect(pages).toBe(1);
  await user.click(input);
  await user.keyboard("{Escape}");
  expect(input).toHaveValue("");
  expect(input).toHaveFocus();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "全局搜索" })).toBeNull());
});

it("按标题查找已打开标签，保留原有查询条件与标签顺序", async () => {
  const user = userEvent.setup();
  useLayoutStore.setState({
    tabs: [
      { path: "/", title: "总览" },
      { path: "/notifications?filter=active", title: "通知中心" },
      { path: "/reports", title: "报告中心" },
    ],
  });
  render(<App />);
  await user.click(await screen.findByRole("button", { name: /切换已打开的标签/ }));
  const input = screen.getByLabelText("查找已打开的标签");
  await user.type(input, "不存在的标题");
  expect(screen.getByText(/没有匹配的标签/)).toBeVisible();
  await user.clear(input);
  await user.type(input, "通知{Enter}");
  await waitFor(() =>
    expect(window.location.pathname + window.location.search).toBe("/notifications?filter=active"),
  );
  expect(useLayoutStore.getState().tabs.map((t) => t.path)).toEqual([
    "/",
    "/notifications?filter=active",
    "/reports",
  ]);
});

it("规划中的报告页可直接转去查阅已生成的总结", async () => {
  window.history.replaceState({}, "", "/reports");
  render(<App />);
  expect(await screen.findByRole("link", { name: "查看直播记录" })).toHaveAttribute(
    "href",
    "/live",
  );
});

it("后台搜索只增加未打开的标签，保留原查询，重开搜索回到普通模式", async () => {
  const user = userEvent.setup();
  window.history.replaceState({}, "", "/tasks?state=failed");
  render(<App />);
  const { palette, input } = await openSearch();
  await user.click(palette.getByRole("button", { name: "后台打开" }));
  await user.type(input, "任务中心{Enter}");
  expect(palette.getByText("标签已打开，已保留原来的位置。")).toBeVisible();
  await user.clear(input);
  await user.type(input, "通知中心{Enter}");
  expect(palette.getByText("已在后台打开通知中心")).toBeVisible();
  expect(useLayoutStore.getState().tabs.map((tab) => tab.path)).toEqual([
    "/",
    "/tasks?state=failed",
    "/notifications",
  ]);
  expect(window.location.search).toBe("?state=failed");
  expect(useLayoutStore.getState().tabHistory[0]).toBe("/tasks");
  fireEvent.keyDown(window, { ctrlKey: true, key: "k" });
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "全局搜索" })).toBeNull());
  const again = await openSearch();
  expect(again.input).toHaveValue("");
  expect(again.palette.getByRole("button", { name: "后台打开" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
});

it("固定标签不参与批量关闭和放弃确认，仍可单独关闭", async () => {
  const user = userEvent.setup();
  const draft = { values: { "prompt-editor": JSON.stringify({ body: "保留修改" }) } };
  useLayoutStore.setState({
    tabs: [
      { path: "/", title: "总览" },
      { path: "/contents", title: "内容中心" },
      { path: "/prompts", title: "提示词工程" },
    ],
    viewStates: { "/prompts": draft },
  });
  render(<App />);
  const prompt = await screen.findByRole("tab", { name: "提示词工程" });
  fireEvent.contextMenu(prompt);
  await user.click(screen.getByRole("menuitem", { name: "固定标签" }));
  await waitFor(() => expect(prompt).toHaveFocus());
  expect(prompt).toHaveAttribute("data-pinned", "true");
  expect(prompt).toHaveAccessibleDescription("已固定，未保存修改");
  fireEvent.contextMenu(prompt);
  await user.click(screen.getByRole("menuitem", { name: "关闭全部未固定标签" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(useLayoutStore.getState().tabs.map((t) => t.path)).toEqual(["/", "/prompts"]);
  await user.click(screen.getByTitle("查看已打开的标签"));
  const popup = within(screen.getByRole("dialog", { name: "已打开的标签" }));
  await user.click(popup.getByRole("button", { name: "关闭 提示词工程" }));
  await user.click(screen.getByRole("button", { name: "取消关闭" }));
  expect(useLayoutStore.getState().viewStates["/prompts"]).toEqual(draft);
  expect(prompt).toHaveAttribute("data-pinned", "true");
});
