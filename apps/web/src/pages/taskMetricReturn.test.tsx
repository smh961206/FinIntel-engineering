import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, expect, it } from "vitest";

import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { sessionTasksHref } from "./live/sessionTasks";

// 先加载真实路由模块，避免把首次转换代码的时间计入界面交互等待。
beforeAll(async () => {
  await import("./TasksPage");
  await import("./SettingsPage");
});

const session = "00000000-0000-4000-8000-000000000222";
const kind = "live_segment.asr";
const path = sessionTasksHref(session, { kind, metric: "retries", sequence: 0 });
const keyword = "复盘 甲";
const taskAt = (index: number) => ({
  ...taskFixture,
  id: "00000000-0000-4000-8000-" + String(101 + index).padStart(12, "0"),
  kind,
  state: "RETRY_WAITING",
  attempt_no: 2,
  context: {
    live_session_id: session,
    content_title: "复盘 甲 " + String(index + 1),
    bills: [
      {
        amount: index === 0 ? null : String(index),
        currency: "CNY",
        unknown: index === 0,
        pending: false,
        estimated: false,
      },
    ],
  },
});
const target = taskAt(0);
const tasks = [target, ...Array.from({ length: 50 }, (_, index) => taskAt(index + 1))];
const detail = "/tasks/" + target.id + "?from=live&live_session_id=" + session;
const summary = { active: 51, waiting: 0, attention: 1, partial: 0, completed_today: 0 };

function mockPages(gate?: Promise<void>) {
  const requests: URLSearchParams[] = [];
  const usage: URLSearchParams[] = [];
  let epoch = "first";
  server.use(
    http.get("*/api/v1/live-sessions/:id", () => HttpResponse.json({}, { status: 404 })),
    http.get("*/api/v1/tasks", async ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      const sort = params.get("sort") ?? "created";
      const rows = sort === "cost" ? [...tasks].reverse() : tasks;
      const cursor = params.get("cursor");
      const prefix = epoch + "-" + sort + "-";
      const offset = !cursor
        ? 0
        : cursor === prefix + "25"
          ? 25
          : cursor === prefix + "50"
            ? 50
            : -1;
      if (offset === 25 && gate) await gate;
      if (offset < 0) return HttpResponse.json({}, { status: 400 });
      return HttpResponse.json({
        items: rows.slice(offset, offset + 25),
        total_count: rows.length,
        next_cursor: offset + 25 < rows.length ? prefix + String(offset + 25) : null,
        sort,
        summary,
      });
    }),
    http.get("*/api/v1/tasks/" + target.id, () => HttpResponse.json(target)),
    http.get("*/api/v1/tasks/" + target.id + "/attempts", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      usage.push(new URL(request.url).searchParams);
      return HttpResponse.json({
        items: [
          {
            reservation_id: "00000000-0000-4000-8000-000000000093",
            provider: "deepseek",
            model_id: "deepseek-tools-asr",
            task_id: target.id,
            task_kind: kind,
            content_title: target.context.content_title,
            creator_name: "测试博主",
            state: "unknown",
            estimated_amount: "0.01",
            actual_amount: null,
            audio_seconds: "61.125",
            tokens: 0,
            currency: "CNY",
            created_at: target.updated_at,
          },
        ],
        total_count: 1,
        next_cursor: null,
      });
    }),
  );
  return {
    requests,
    usage,
    refresh: () => {
      epoch = "fresh";
    },
  };
}

it("直播重试按费用重排后键盘逐页核对全集，跨任务和费用标签刷新返回原页", async () => {
  const { requests, usage, refresh } = mockPages();
  window.history.replaceState({}, "", path);
  const app = render(<App />);
  const user = userEvent.setup();
  async function enter(control: HTMLElement) {
    control.focus();
    expect(control).toHaveFocus();
    await user.keyboard("{Enter}");
  }
  const list = within(await screen.findByTestId("tasks-page"));
  fireEvent.change(list.getByLabelText("搜索任务"), { target: { value: keyword } });
  const q = "直播重试 " + keyword;
  await waitFor(() => expect(requests.at(-1)?.get("q")).toBe(q));
  await enter(list.getByRole("button", { name: "平铺" }));
  const next = async () => {
    const button = await list.findByRole("button", { name: "下一页" });
    await waitFor(() => expect(button).toBeEnabled());
    await enter(button);
  };
  await next();
  await list.findByText(/第 2 \/ 3 页/);
  expect(requests.at(-1)?.get("cursor")).toBe("first-created-25");
  const start = requests.length;
  await user.selectOptions(list.getByLabelText("平铺排序"), "cost");
  const ids: string[] = [];
  for (let page = 1; page <= 3; page++) {
    if (page > 1) await next();
    await list.findByText(new RegExp("第 " + String(page) + " / 3 页"));
    const links = list
      .getAllByRole("link")
      .filter((link) => link.getAttribute("href")?.startsWith("/tasks/"));
    ids.push(...links.map((link) => (link as HTMLAnchorElement).pathname.slice("/tasks/".length)));
  }
  expect(ids).toEqual(tasks.map((row) => row.id).reverse());
  expect(requests.slice(start).map((p) => p.get("cursor"))).toEqual([
    null,
    "first-cost-25",
    "first-cost-50",
  ]);
  await enter(list.getByRole("link", { name: /复盘 甲 1/ }));
  await enter(await screen.findByRole("link", { name: "前往处理 · 用量与费用" }));
  const records = within(await screen.findByRole("table", { name: "调用记录" }));
  expect(usage.at(-1)?.get("q")).toBe(target.id);
  const back = records.getByRole("link", { name: /复盘 甲 1/ });
  expect(back).toHaveAttribute("href", detail);
  await enter(back);
  expect(await screen.findByRole("link", { name: "返回直播" })).toHaveAttribute(
    "href",
    "/live/" + session,
  );
  app.unmount();
  const before = requests.length;
  refresh();
  render(<App />);
  await enter(await screen.findByRole("tab", { name: "任务中心" }));
  const restored = within(await screen.findByTestId("tasks-page"));
  expect(restored.getByLabelText("平铺排序")).toHaveValue("cost");
  expect(restored.getByLabelText("搜索任务")).toHaveValue(keyword);
  expect(location.pathname + location.search).toBe(path);
  await restored.findByText(/第 3 \/ 3 页/);
  expect(restored.getByRole("link", { name: /复盘 甲 1/ })).toHaveAttribute("href", detail);
  expect(requests.slice(before).map((p) => p.get("cursor"))).toEqual([
    null,
    "fresh-cost-25",
    "fresh-cost-50",
  ]);
  for (const params of requests.slice(start)) {
    expect(Object.fromEntries(params)).toMatchObject({
      kind,
      live_session_id: session,
      sequence: "0",
      q,
      sort: "cost",
      limit: "25",
      include_summary: "true",
    });
    expect(params.has("metric")).toBe(false);
  }
}, 15000);

it.each([
  ["/tasks?state=active", "tasks.page"],
  ["/tasks?from=overview&state=active", "tasks.overview.page"],
])("旧标签 %s 只恢复本入口的已保存页码", async (url, key) => {
  const { requests } = mockPages();
  useLayoutStore.getState().setTabValue(
    "/tasks",
    key,
    JSON.stringify({
      scope: JSON.stringify(["active", "", "", "", false, null]),
      page: 1,
    }),
  );
  window.history.replaceState({}, "", url);
  render(<App />);
  const list = within(await screen.findByTestId("tasks-page"));
  await list.findByText(/第 2 \/ 3 页/);
  expect(requests.map((p) => p.get("cursor"))).toEqual([null, "first-created-25"]);
  for (const p of requests) {
    expect(p.get("states")).toContain("RUNNING");
    expect(p.has("live_session_id")).toBe(false);
    expect(p.has("q")).toBe(false);
  }
});

it("跨标签恢复直播任务时按键立即停止续读，迟到结果不改普通页码或抢走焦点", async () => {
  let release = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const { requests } = mockPages(gate);
  const ordinary = JSON.stringify({
    scope: JSON.stringify(["done", "", "", "", false, null]),
    page: 4,
  });
  const liveScope = JSON.stringify(["", kind, "", session, false, 0, { q: "直播重试" }, null]);
  const { setTabValue } = useLayoutStore.getState();
  setTabValue("/tasks", "tasks.page", ordinary);
  setTabValue("/tasks", "tasks.live.page", JSON.stringify({ scope: liveScope, page: 2 }));
  window.history.replaceState({}, "", path);
  render(<App />);
  const input = await screen.findByLabelText("搜索任务");
  try {
    await screen.findByText("正在恢复之前的页码…");
    await waitFor(() => expect(requests.at(-1)?.get("cursor")).toBe("first-created-25"));
    input.focus();
    await userEvent.keyboard("{ArrowLeft}");
  } finally {
    release();
  }
  await waitFor(() => expect(screen.getByRole("button", { name: "下一页" })).toBeEnabled());
  expect(input).toHaveFocus();
  expect(screen.getByText(/第 1 \/ 3 页/)).toBeVisible();
  const saved = useLayoutStore.getState().viewStates["/tasks"]?.values;
  expect(saved?.["tasks.page"]).toBe(ordinary);
  expect(saved?.["tasks.live.page"]).toBe(JSON.stringify({ scope: liveScope, page: 0 }));
  expect(requests.map((p) => p.get("cursor"))).toEqual([null, "first-created-25"]);
});
