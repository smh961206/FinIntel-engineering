import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";
import { taskFixture } from "../test/fixtures";
import { session } from "../test/liveWorkbench";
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

it("快速搜索三组首批各显示五条，键盘可跨组，显示更多按游标追加并去重", async () => {
  const user = userEvent.setup();
  const sources = [
    ["creators", "博主"],
    ["live-sessions", "直播场次"],
    ["tasks", "任务"],
  ] as const;
  for (const [path] of sources) {
    server.use(
      http.get(`*/api/v1/${path}`, ({ request }) => {
        const params = new URL(request.url).searchParams;
        if (!params.has("q"))
          return HttpResponse.json({ items: [], accounts: [], next_cursor: null });
        const next = params.get("cursor") === `${path}-next`;
        // 续页与首批重叠一条，防止翻页后重复渲染。
        const ids = (next ? [5, 6, 7, 8, 9, 10] : [1, 2, 3, 4, 5, 6]).slice(
          0,
          Number(params.get("limit")),
        );
        const items = ids.map((i) => {
          const id = `${String(i).padStart(8, "0")}-0000-4000-8000-000000000000`;
          if (path === "creators") return { id, name: `山海博主${i}`, active: true, revision: 1 };
          if (path === "live-sessions") return { ...session, id, title: `山海直播${i}` };
          return { ...taskFixture, id };
        });
        return HttpResponse.json({
          items,
          accounts: [],
          next_cursor: next ? null : `${path}-next`,
        });
      }),
    );
  }
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "搜索或跳转" }));
  const dialog = within(await screen.findByRole("dialog", { name: "全局搜索" }));
  await user.type(dialog.getByLabelText("全局搜索关键词"), "山海");
  async function expectFirstPage(palette: typeof dialog) {
    const counts = [];
    for (const [, name] of sources) {
      const group = within(await palette.findByRole("region", { name }));
      counts.push(group.getAllByRole("listitem").length);
    }
    expect(counts).toEqual([5, 5, 5]);
  }
  await expectFirstPage(dialog);
  await user.keyboard("{ArrowDown>6/}");
  expect(dialog.getByRole("button", { name: /山海直播1/ })).toHaveFocus();
  for (const [, name] of sources) {
    const group = within(dialog.getByRole("region", { name }));
    await user.click(group.getByRole("button", { name: `显示更多${name}` }));
    await waitFor(() => expect(group.getAllByRole("listitem")).toHaveLength(10));
    expect(group.queryByRole("button", { name: `显示更多${name}` })).toBeNull();
  }

  await user.keyboard("{Control>}k{/Control}");
  await screen.findByRole("button", { name: "搜索或跳转" });
  await user.keyboard("{Control>}k{/Control}");
  const reopened = within(await screen.findByRole("dialog", { name: "全局搜索" }));
  await user.type(reopened.getByLabelText("全局搜索关键词"), "山海");
  await expectFirstPage(reopened);
});

it("键盘加载末页后可从新增首项继续选择，清空后同词搜索回到首批", async () => {
  const user = userEvent.setup();
  server.use(
    http.get("*/api/v1/creators", ({ request }) => {
      const params = new URL(request.url).searchParams;
      const next = params.get("cursor") === "next";
      const ids = !params.has("q") ? [] : next ? [2, 3] : [1, 2];
      return HttpResponse.json({
        items: ids.map((i) => ({ id: String(i), name: `清泉博主${i}`, active: true, revision: 1 })),
        accounts: [],
        next_cursor: next ? null : "next",
      });
    }),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "搜索或跳转" }));
  const dialog = within(await screen.findByRole("dialog", { name: "全局搜索" }));
  const search = dialog.getByLabelText("全局搜索关键词");
  await user.type(search, "清泉");
  const more = await dialog.findByRole("button", { name: "显示更多博主" });
  await user.keyboard("{ArrowDown>2/}");
  await user.tab();
  expect(more).toHaveFocus();
  await user.keyboard("{Enter}");
  const added = await dialog.findByRole("button", { name: /清泉博主3/ });
  expect(added).toHaveFocus();
  await user.keyboard("{ArrowUp}");
  expect(dialog.getByRole("button", { name: /清泉博主2/ })).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(search).toHaveFocus();
  await user.type(search, "清泉");
  expect(await dialog.findByRole("button", { name: /清泉博主1/ })).toBeVisible();
  expect(dialog.queryByRole("button", { name: /清泉博主3/ })).toBeNull();
  expect(dialog.getByRole("button", { name: "显示更多博主" })).toBeEnabled();
});

it.each([false, true])("任务续页重试不重复请求，焦点是否已离开按钮为 %s", async (leave) => {
  const user = userEvent.setup();
  let requests = 0;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  server.use(
    http.get("*/api/v1/tasks", async ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (!params.has("q")) return HttpResponse.json({ items: [], next_cursor: null });
      if (!params.has("cursor"))
        return HttpResponse.json({ items: [taskFixture], next_cursor: "next" });
      if (++requests === 1) return new HttpResponse(null, { status: 503 });
      await gate;
      return HttpResponse.json({
        items: [{ ...taskFixture, id: "abcdef12-0000-4000-8000-000000000001" }],
        next_cursor: null,
      });
    }),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "搜索或跳转" }));
  const dialog = within(await screen.findByRole("dialog", { name: "全局搜索" }));
  const search = dialog.getByLabelText("全局搜索关键词");
  await user.type(search, "任务续页");
  const more = await dialog.findByRole("button", { name: "显示更多任务" });
  more.focus();
  await user.keyboard("{Enter}");
  expect(await dialog.findByRole("button", { name: "重试加载" })).toHaveFocus();
  await user.keyboard("{Enter}");
  try {
    expect(await dialog.findByRole("button", { name: "正在加载…" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await user.keyboard("{Enter}");
    if (leave) await user.click(search);
  } finally {
    release();
  }
  const added = await dialog.findByRole("button", { name: /abcdef12/ });
  expect(requests).toBe(2);
  expect(leave ? search : added).toHaveFocus();
});

it("全局搜索与任务中心共用已恢复、费用待核及交付待核语义", async () => {
  const user = userEvent.setup();
  const items = ["RECOVERED", "BILLING", "DELIVERY"].map((state, i) => ({
    ...taskFixture,
    id: taskFixture.id.slice(0, -1) + String(i),
    state: "FAILED",
    context: {
      creator_name: "同名博主",
      content_title: "收盘复盘",
      platform: i === 0 ? "bilibili" : "douyin",
      historical_state: i === 0 ? state : "RECONCILING",
      reconciliation_kind: i === 0 ? null : state,
    },
  }));
  server.use(
    http.get("*/api/v1/tasks", () =>
      HttpResponse.json({ items, next_cursor: null, total_count: items.length }),
    ),
  );
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "搜索或跳转" }));
  await user.type(screen.getByLabelText("全局搜索关键词"), "历史");
  const dialog = within(screen.getByRole("dialog", { name: "全局搜索" }));
  for (const label of ["已恢复", "费用待核", "交付待核"])
    expect(await dialog.findByText(new RegExp(label + " · #"))).toBeVisible();
  expect(dialog.getAllByText(/同名博主 · 收盘复盘/)).toHaveLength(3);
  expect(dialog.getByText(/B站 · .*已恢复/)).toBeVisible();
  expect(dialog.getByText(/抖音 · .*费用待核/)).toBeVisible();
  expect(dialog.queryByText(/失败 · #/)).toBeNull();
});
