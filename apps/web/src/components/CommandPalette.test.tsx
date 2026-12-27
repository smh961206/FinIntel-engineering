import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";
import { server } from "../test/server";

it("从匹配项清空搜索并退出后归还触发点，输入法确认不会误跳", async () => {
  const user = userEvent.setup();
  render(<App />);
  const trigger = await screen.findByRole("button", { name: "搜索或跳转" });
  fireEvent.keyDown(window, { key: "k", ctrlKey: true, isComposing: true });
  fireEvent.keyDown(window, { key: "k", ctrlKey: true, keyCode: 229 });
  expect(screen.queryByRole("dialog")).toBeNull();
  await user.click(trigger);
  const search = await screen.findByLabelText("全局搜索关键词");
  await user.type(search, "费用");
  fireEvent.keyDown(search, { key: "Enter", keyCode: 229 });
  expect(search).toHaveFocus();
  await user.keyboard("{ArrowDown}{Escape}");
  expect(search).toHaveValue("");
  expect(search).toHaveFocus();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
});

it("全局搜索组词时不发送拼音，确认后再搜索", async () => {
  const user = userEvent.setup();
  const queries: string[] = [];
  server.use(
    http.get("*/api/v1/creators", ({ request }) => {
      const q = new URL(request.url).searchParams.get("q");
      if (q) queries.push(q);
      return HttpResponse.json({ items: [], accounts: [], next_cursor: null });
    }),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "搜索或跳转" }));
  const search = await screen.findByLabelText("全局搜索关键词");
  fireEvent.compositionStart(search);
  fireEvent.change(search, { target: { value: "haifeng" } });
  await new Promise((resolve) => setTimeout(resolve, 250));
  fireEvent.change(search, { target: { value: "海风" } });
  fireEvent.compositionEnd(search);
  await waitFor(() => expect(queries).toContain("海风"));
  expect(queries).toEqual(["海风"]);
});

it("博主搜索失权，换回刚才的关键词也必须重新核验，不能从缓存跳转", async () => {
  const user = userEvent.setup();
  let requests = 0;
  server.use(
    http.get("*/api/v1/tasks", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get("*/api/v1/live-sessions", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get("*/api/v1/creators", ({ request }) => {
      if (!new URL(request.url).searchParams.has("q"))
        return HttpResponse.json({ items: [], accounts: [], next_cursor: null });
      requests++;
      if (requests > 1) return new HttpResponse(null, { status: 403 });
      return HttpResponse.json({
        items: [
          {
            id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            name: "海风旧结果",
            active: true,
            revision: 1,
          },
        ],
        accounts: [],
        next_cursor: null,
      });
    }),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "搜索或跳转" }));
  const dialog = within(await screen.findByRole("dialog", { name: "全局搜索" }));
  const search = dialog.getByLabelText("全局搜索关键词");
  fireEvent.change(search, { target: { value: "海风" } });
  expect(await dialog.findByRole("button", { name: /海风旧结果/ })).toBeVisible();
  fireEvent.change(search, { target: { value: "林海" } });
  expect(await dialog.findByRole("button", { name: "重试博主搜索" })).toBeVisible();
  fireEvent.change(search, { target: { value: "海风" } });
  await waitFor(() => expect(requests).toBe(3));
  expect(await dialog.findByRole("button", { name: "重试博主搜索" })).toBeVisible();
  expect(dialog.queryByRole("button", { name: /海风旧结果/ })).toBeNull();
  await user.keyboard("{Enter}");
  expect(window.location.pathname).toBe("/");
});

it("已打开列表从结果按 Esc 清词并回输入框，可继续输入，第二次 Esc 退出并回原按钮", async () => {
  useLayoutStore.setState({
    tabs: [
      { path: "/", title: "总览" },
      { path: "/reports", title: "报告中心" },
    ],
  });
  const user = userEvent.setup();
  render(<App />);
  const trigger = await screen.findByRole("button", { name: /切换已打开的标签/ });
  await user.click(trigger);
  const input = await screen.findByLabelText("查找已打开的标签");
  await user.type(input, "报告");
  fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
  expect(input).toHaveFocus();
  await user.keyboard("{ArrowDown}");
  expect(screen.getByRole("button", { name: "报告中心" })).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(input).toHaveFocus();
  expect(input).toHaveValue("");
  await user.keyboard("总览");
  expect(input).toHaveValue("总览");
  await user.keyboard("{Escape}{Escape}");
  await waitFor(() => expect(trigger).toHaveFocus());
});
