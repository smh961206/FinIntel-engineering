import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../../App";
import type { ApiSchemas } from "../../api/client";
import { server } from "../../test/server";
import { externalServicesFixture, taskFixture } from "../../test/fixtures";
import { useLayoutStore } from "../../stores/layoutStore";
import { billingCall } from "../billingNavigation";
import { taskKindsForFilter } from "../taskPresentation";

const taskId = "00000000-0000-4000-8000-000000000101";
const usageRow: ApiSchemas["ExternalServiceUsage"] = {
  reservation_id: "00000000-0000-4000-8000-000000000093",
  provider: "deepseek",
  model_id: "deepseek-tools-asr",
  task_id: taskId,
  task_kind: "live_segment.asr",
  content_title: "盘后复盘",
  creator_name: "测试博主",
  state: "settled",
  estimated_amount: "0.01",
  actual_amount: "0.0067",
  audio_seconds: "61.125",
  tokens: 0,
  currency: "CNY",
  created_at: "2026-12-21T00:00:00Z",
};

it("账单展示人工上限估算，待对账预留不显示入账金额，隐藏任务不提供跳转", async () => {
  const items: ApiSchemas["ExternalServiceUsage"][] = [
    {
      ...usageRow,
      actual_amount: "0.01",
      cost_sources: [{ source: "manual_upper_bound", amount: "0.01" }],
    },
    {
      ...usageRow,
      reservation_id: "00000000-0000-4000-8000-000000000094",
      actual_amount: null,
      estimated_amount: "0.025",
      state: "unknown",
      task_id: null,
      task_kind: null,
      cost_sources: [],
    },
  ];
  server.use(
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({ items, total_count: items.length, next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/settings/billing?tab=calls");
  render(<App />);
  const records = within(await screen.findByRole("table", { name: "调用记录" }, { timeout: 5000 }));
  const amount = records.getByText("¥0.01");
  expect(amount).toBeVisible();
  expect(amount.nextElementSibling).toHaveTextContent("人工按上限核账（估算）");
  expect(records.getByText("预留上限 ¥0.025")).toBeVisible();
  expect(records.getByText("待对账")).toBeVisible();
  expect(records.getByText(/请先核对该笔预留和供应商账单，确认前请勿重复提交/)).toBeVisible();
  expect(records.getAllByRole("link")).toHaveLength(2);
  expect(records.getAllByRole("link", { name: /定位调用/ })).toHaveLength(1);
  expect(records.getByText("未关联任务")).toBeVisible();
});

it("账单分行显示合计与多项计价来源，保留小额精度", async () => {
  const item = {
    ...usageRow,
    actual_amount: "0.04054824",
    cost_sources: [
      { source: "reported", amount: "0.04054823" },
      { source: "estimated", amount: "0.00000001" },
    ],
  };
  server.use(
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({ items: [item], total_count: 1, next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/settings/billing?tab=calls");
  render(<App />);
  const records = within(await screen.findByRole("table", { name: "调用记录" }, { timeout: 5000 }));
  expect(records.getAllByText("¥0.0405")).toHaveLength(2);
  expect(records.getByText("定价估算")).toHaveTextContent("<¥0.0001");
  expect(records.getByText("2026/12/21 08:00")).toHaveAttribute("title", "2026/12/21 08:00:00");
  await userEvent.click(screen.getByRole("button", { name: "查看精确值" }));
  expect(records.getByText("2026/12/21 08:00:00")).toBeVisible();
  expect(records.getByText("音频 1 分 1.125 秒")).toBeVisible();
  expect(records.getByText("¥0.04054824")).toBeVisible();
  expect(records.getByText("按供应商报告用量计价")).toHaveTextContent("¥0.04054823");
  expect(records.getByText("定价估算")).toHaveTextContent("¥0.00000001");
});

it("用量与费用独立展示入账汇总和调用记录，支持筛选、分页和跳转任务详情", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  let nextAttempts = 0;
  const state: ApiSchemas["ExternalServicesState"] = {
    a_share_provider: "hithink",
    catalog: [],
    providers: [
      {
        id: "00000000-0000-4000-8000-000000000091",
        provider: "deepseek",
        capability: "asr",
        model_id: "deepseek-tools-asr",
        endpoint: "https://api.deepseek.com/v1/tools/asr",
        registered_active: true,
        credential_managed: true,
        pricing: { rate_per_hour: "0.8", price_version: "fixture" },
        created_at: "2026-12-21T00:00:00Z",
      },
    ],
    published: {
      revision: 0,
      published_at: null,
      state: "published",
      policy: {
        paused: false,
        disabled_provider_ids: [],
        scope: "authorized",
        scope_ids: [],
        daily_limit: null,
        monthly_limit: null,
      },
    },
    budget: {
      currency: "CNY",
      daily_limit: "2.00",
      monthly_limit: "10.00",
      day_spent: "0.00",
      month_spent: "9.70845380",
      month_tokens: 12345,
      month_audio_seconds: "3661.125",
      day_reserved: "0.00",
      month_reserved: "0.00",
      revision: 1,
    },
  };
  server.use(
    http.get("*/api/v1/external-services", () => HttpResponse.json(state)),
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      if (params.get("state") === "unknown")
        return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
      if (params.get("cursor") === "page2") {
        if (++nextAttempts === 1) return HttpResponse.json({}, { status: 400 });
        return HttpResponse.json({
          items: [{ ...usageRow, creator_name: "历史记录" }],
          total_count: 11,
          next_cursor: null,
        });
      }
      if (params.has("task_kind"))
        return HttpResponse.json({ items: [usageRow], total_count: 1, next_cursor: null });
      return HttpResponse.json({
        items: Array.from({ length: 10 }, (_, i) => ({
          ...usageRow,
          reservation_id: `00000000-0000-4000-8000-00000000009${i}`,
        })),
        total_count: 11,
        next_cursor: "page2",
      });
    }),
  );
  window.history.replaceState({}, "", "/settings/billing");
  render(<App />);
  expect(
    await screen.findByRole("heading", { name: "用量与费用" }, { timeout: 5000 }),
  ).toBeVisible();
  const settings = screen.getByRole("navigation", { name: "设置分区" });
  expect(within(settings).getByRole("link", { name: "用量与费用" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  const bills = within(screen.getByRole("region", { name: "用量与费用" }));
  expect(bills.getByText("今日费用")).toBeVisible();
  expect(bills.getByText("用量 12,345 Token · 音频 1 小时 1 分 1.1 秒")).toBeVisible();
  expect(bills.getByText("¥0.00")).toBeVisible();
  expect(bills.getByText("¥9.71")).toHaveAttribute("title", "¥9.7084538");
  expect(screen.queryByRole("columnheader", { name: "博主" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "调用明细" }));
  const kindFilter = await screen.findByLabelText("任务类型");
  expect(within(kindFilter).queryByRole("option", { name: "提示词样本回放" })).toBeNull();
  expect(
    within(kindFilter).getByRole("option", { name: "逐字稿校对 A/B 评测" }),
  ).toBeInTheDocument();
  expect(within(kindFilter).getByRole("option", { name: "阶段报告" })).toBeInTheDocument();
  expect(await screen.findByText(/第 1 \/ 2 页/)).toBeVisible();
  const records = within(screen.getByRole("table", { name: "调用记录" }));
  expect(records.getByRole("columnheader", { name: "用量" })).toBeInTheDocument();
  expect(records.getByRole("columnheader", { name: "费用" })).toBeInTheDocument();
  expect(records.queryByRole("columnheader", { name: "预留" })).toBeNull();
  expect(records.getAllByText("音频 1 分 1.1 秒")).toHaveLength(10);
  expect(records.queryByText("¥0.01")).toBeNull();
  const taskLink = screen.getAllByRole("link", { name: /盘后复盘/ })[0];
  if (!taskLink) throw new Error("缺少账单任务链接");
  expect(taskLink).toHaveAttribute("href", `/tasks/${taskId}`);
  expect(Array.from(taskLink.children).map((element) => element.textContent)).toEqual([
    "盘后复盘",
    "直播转写 · 测试博主",
    "#00000000",
  ]);
  expect(screen.queryByText("盘后复盘 · 测试博主")).toBeNull();
  await user.click(screen.getByRole("button", { name: "下一页" }));
  await user.click(await screen.findByRole("button", { name: "重试加载" }));
  expect((await screen.findAllByText(/历史记录/)).length).toBeGreaterThan(0);
  await user.selectOptions(screen.getByLabelText("任务类型"), "live");
  await waitFor(() =>
    expect(requests.at(-1)?.get("task_kind")).toBe(taskKindsForFilter("live").join(",")),
  );
  await user.selectOptions(screen.getByLabelText("任务类型"), "prompt");
  await waitFor(() =>
    expect(requests.at(-1)?.get("task_kind")).toBe(
      "prompt.test.correction,prompt.test.reading,prompt.test.topics,prompt.test.summary,prompt.test.partial_report",
    ),
  );
  await user.selectOptions(screen.getByLabelText("任务类型"), "live_segment.asr");
  expect(await screen.findByText("共 1 笔")).toBeVisible();
  expect(requests.at(-1)?.has("cursor")).toBe(false);
  await user.selectOptions(screen.getByLabelText("供应商"), "deepseek");
  await user.selectOptions(screen.getByLabelText("结算状态"), "unknown");
  expect(await screen.findByText("没有匹配的调用记录")).toBeVisible();
  await user.selectOptions(screen.getByLabelText("结算状态"), "settled");
  await user.click(screen.getByRole("button", { name: /调用日期/ }));
  const calendar = within(await screen.findByLabelText("调用日期（北京时间）"));
  fireEvent.change(await calendar.findByLabelText("开始日期", {}, { timeout: 4000 }), {
    target: { value: "2026-12-01" },
  });
  fireEvent.change(calendar.getByLabelText("结束日期"), { target: { value: "2026-12-21" } });
  await user.click(calendar.getByRole("button", { name: "应用" }));
  await user.type(screen.getByLabelText("搜索调用记录"), "测试博主");
  await waitFor(() =>
    expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({
      provider: "deepseek",
      task_kind: "live_segment.asr",
      state: "settled",
      date_from: "2026-12-01",
      date_to: "2026-12-21",
      q: "测试博主",
      limit: "10",
    }),
  );
  expect(await screen.findByText("¥0.0067", { exact: false })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "清除筛选" }));
  expect(await screen.findByText(/第 1 \/ 2 页/)).toBeVisible();
}, 10000);

it("旧费用锚点跳转到用量与费用页", async () => {
  server.use(
    http.get("*/api/v1/external-services", () =>
      HttpResponse.json({
        a_share_provider: "hithink",
        catalog: [],
        providers: [],
        published: {
          revision: 0,
          published_at: null,
          state: "published",
          policy: {
            paused: false,
            disabled_provider_ids: [],
            scope: "authorized",
            scope_ids: [],
            daily_limit: null,
            monthly_limit: null,
          },
        },
        budget: {
          currency: "CNY",
          daily_limit: "0.00",
          monthly_limit: "0.00",
          day_spent: "0.00",
          month_spent: "0.00",
          day_reserved: "0.00",
          month_reserved: "0.00",
          revision: 0,
        },
      } satisfies ApiSchemas["ExternalServicesState"]),
    ),
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/settings/providers#usage-bills");
  render(<App />);
  await waitFor(() => expect(window.location.pathname).toBe("/settings/billing"));
  expect(
    await screen.findByRole("heading", { name: "用量与费用" }, { timeout: 5000 }),
  ).toBeVisible();
});

it("任务范围与普通筛选取交集，无匹配和清除筛选均保留来源", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      const items = params.get("state") === "unknown" ? [] : [usageRow];
      return HttpResponse.json({ items, total_count: items.length, next_cursor: null });
    }),
  );
  const scope = `?task=${taskId}&from=notice`;
  window.history.replaceState({}, "", "/settings/billing" + scope);
  render(<App />);
  const source = await screen.findByRole("button", { name: "移除任务范围" }, { timeout: 5000 });
  expect(source).toHaveTextContent(taskId);
  const search = screen.getByLabelText("搜索调用记录");
  expect(search).toHaveValue("");
  expect(search).toHaveAttribute("maxlength", "83");
  expect(screen.queryByRole("button", { name: "清除筛选" })).toBeNull();
  await user.click(screen.getByRole("button", { name: /调用日期/ }));
  const calendar = within(await screen.findByLabelText("调用日期（北京时间）"));
  fireEvent.change(await calendar.findByLabelText("开始日期", {}, { timeout: 4000 }), {
    target: { value: "2026-12-01" },
  });
  fireEvent.change(calendar.getByLabelText("结束日期"), { target: { value: "2026-12-21" } });
  await user.click(calendar.getByRole("button", { name: "应用" }));
  await user.selectOptions(screen.getByLabelText("任务类型"), "live_segment.asr");
  await user.selectOptions(screen.getByLabelText("结算状态"), "unknown");
  await user.type(search, "复盘 转写");
  await waitFor(() =>
    expect(Object.fromEntries(requests.at(-1) ?? [])).toEqual({
      q: taskId + " 复盘 转写",
      task_id: taskId,
      date_from: "2026-12-01",
      date_to: "2026-12-21",
      task_kind: "live_segment.asr",
      state: "unknown",
      limit: "10",
    }),
  );
  expect(await screen.findByText("没有匹配的调用记录")).toBeVisible();
  expect(source).toBeVisible();
  await user.click(screen.getByRole("button", { name: "清除筛选" }));
  expect(await screen.findByRole("table", { name: "调用记录" })).toBeVisible();
  expect(search).toHaveValue("");
  expect(window.location.search).toBe(scope);
  expect(source).toBeVisible();
  expect(requests.every((params) => params.get("q")?.split(" ")[0] === taskId)).toBe(true);
  await user.click(source);
  await waitFor(() => expect(requests.at(-1)?.has("q")).toBe(false));
  expect(window.location.search).toBe("?from=notice");
  expect(screen.getByLabelText("搜索调用记录")).toHaveAttribute("maxlength", "120");
});

it("来源无效时不降级为关键词搜索，后退到空编号也不展示缓存的全部调用", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: [usageRow], total_count: 1, next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/settings/billing?task=");
  window.history.pushState({}, "", "/settings/billing?reservation=deepseek");
  render(<App />);
  expect(await screen.findByText("来源编号无效，无法定位调用记录")).toBeVisible();
  expect(requests).toHaveLength(0);
  await user.click(screen.getByRole("button", { name: "移除无效范围" }));
  expect(await screen.findByRole("table", { name: "调用记录" })).toBeVisible();
  expect(requests.at(-1)?.has("q")).toBe(false);
  window.history.back();
  expect(await screen.findByText("来源编号无效，无法定位调用记录")).toBeVisible();
  expect(window.location.search).toBe("?task=");
  expect(screen.queryByRole("table", { name: "调用记录" })).toBeNull();
  expect(requests).toHaveLength(1);
});

it.each(["task", "reservation"])("拒绝重复的 %s 范围，避免按首个编号显示错误账单", async (key) => {
  const called: string[] = [];
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      called.push(request.url);
      return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
    }),
  );
  const query = new URLSearchParams([
    [key, taskId],
    [key, usageRow.reservation_id],
  ]);
  window.history.replaceState({}, "", "/settings/billing?" + query.toString());
  render(<App />);
  expect(await screen.findByText("来源编号无效，无法定位调用记录")).toBeVisible();
  expect(called).toHaveLength(0);
});

const session = "00000000-0000-4000-8000-000000000203";
const template = "00000000-0000-4000-8000-000000000204";
const version = "00000000-0000-4000-8000-000000000205";
const review = `reviewTemplate=${template}&reviewVersion=${version}&reviewTask=${taskId}`;

it.each(["live", "review-directory", "review-template"])(
  "从 %s 的任务查费用并返回，行链接和空态都复用已核对的任务来源",
  async (from) => {
    const user = userEvent.setup();
    const live = from === "live";
    const query = live ? "live_session_id=" + session : review;
    const path = `/tasks/${taskId}?from=${from}&${query}`;
    const kind = live ? "live_segment.correct" : "prompt.test.correction";
    server.use(
      http.get("*/api/v1/tasks/" + taskId, () =>
        HttpResponse.json({
          ...taskFixture,
          kind,
          state: "RETRY_WAITING",
          context: {
            live_session_id: live ? session : null,
            bills: [
              { amount: null, currency: "CNY", unknown: true, pending: false, estimated: false },
            ],
          },
        }),
      ),
      http.get("*/api/v1/tasks/" + taskId + "/attempts", () =>
        HttpResponse.json({ items: [], next_cursor: null, total_count: 0 }),
      ),
      http.get(`*/api/v1/prompts/${template}/tests`, () =>
        HttpResponse.json({ items: [{ id: taskId }] }),
      ),
      http.get(`*/api/v1/prompt-versions/${version}`, () =>
        HttpResponse.json({ id: version, template_id: template }),
      ),
      http.get("*/api/v1/external-services/usage", ({ request }) => {
        const params = new URL(request.url).searchParams;
        const items = params.has("state") ? [] : [{ ...usageRow, task_kind: kind }];
        return HttpResponse.json({ items, total_count: items.length, next_cursor: null });
      }),
    );
    window.history.replaceState({}, "", path);
    render(<App />);
    const back = live ? "返回直播" : "返回评测历史";
    expect(await screen.findByRole("link", { name: back })).toBeVisible();
    await user.click(await screen.findByRole("link", { name: "前往处理 · 用量与费用" }));
    const records = within(await screen.findByRole("table", { name: "调用记录" }));
    expect(records.getByRole("link", { name: /定位调用/ })).toHaveAttribute("href", path);
    const taskLink = records.getByRole("link", { name: /盘后复盘/ });
    expect(taskLink).toHaveAttribute("href", path);
    await user.click(taskLink);
    expect(await screen.findByRole("link", { name: back })).toBeVisible();
    expect(window.location.pathname + window.location.search).toBe(path);
    await user.click(await screen.findByRole("link", { name: "前往处理 · 用量与费用" }));
    await user.selectOptions(await screen.findByLabelText("结算状态"), "unknown");
    const empty = await screen.findByRole("link", { name: "返回任务详情" });
    expect(empty).toHaveAttribute("href", path);
    await user.click(empty);
    expect(await screen.findByRole("link", { name: back })).toBeVisible();
    expect(window.location.pathname + window.location.search).toBe(path);
  },
);

it.each([
  `/tasks/${session}?from=live&live_session_id=${session}`,
  `/tasks/${taskId}?from=live&live_session_id=${session}&next=https://invalid.example`,
  `/tasks/${taskId}?from=live&live_session_id=bad`,
  `/tasks/${taskId}?from=review-template&${review.replace(taskId, session)}`,
])("账单不沿用其他任务或夹带额外参数的来源 · %s", async (path) => {
  useLayoutStore.setState({ tabs: [{ path, title: "任务详情" }] });
  server.use(
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({ items: [usageRow], total_count: 1, next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/settings/billing?task=" + taskId);
  render(<App />);
  const records = within(await screen.findByRole("table", { name: "调用记录" }));
  for (const link of records.getAllByRole("link"))
    expect(link).toHaveAttribute("href", "/tasks/" + taskId);
});

function openReservation() {
  window.history.replaceState(
    { usr: { billingTaskId: taskId, billingReservationId: usageRow.reservation_id } },
    "",
    "/settings/billing?reservation=" + usageRow.reservation_id,
  );
  render(<App />);
}

it("从任务带入的预留返回了另一任务时不显示错场账单，也不提供定位", async () => {
  server.use(
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({
        items: [{ ...usageRow, task_id: session }],
        total_count: 1,
        next_cursor: null,
      }),
    ),
  );
  openReservation();
  expect(await screen.findByText("调用记录与来源编号不匹配，请重试或移除范围。")).toBeVisible();
  expect(screen.queryByRole("table", { name: "调用记录" })).toBeNull();
});

it.each(["原调用", "搜索", "滚动"])(
  "单笔费用加载后仅定位一次，用户操作优先 · %s",
  async (action) => {
    let release = () => {};
    const ready = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.get("*/api/v1/external-services/usage", async () => {
        await ready;
        return HttpResponse.json({ items: [usageRow], total_count: 1, next_cursor: null });
      }),
    );
    openReservation();
    const search = await screen.findByLabelText("搜索调用记录");
    if (action === "搜索") search.focus();
    if (action === "滚动") fireEvent.wheel(window);
    release();
    const link = await screen.findByRole("link", { name: /定位调用/ });
    if (action === "原调用") expect(link).toHaveFocus();
    else expect(link).not.toHaveFocus();
    if (action === "搜索") expect(search).toHaveFocus();
    search.focus();
    await userEvent.click(screen.getByRole("button", { name: "刷新记录" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "刷新记录" })).toBeEnabled());
    expect(link).not.toHaveFocus();
  },
);

it("预留来源不匹配，即使打开同名任务也不显示返回入口", async () => {
  useLayoutStore.setState({ tabs: [{ path: "/tasks/" + taskId, title: "任务详情" }] });
  server.use(
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
  );
  window.history.replaceState(
    { usr: { billingTaskId: taskId, billingReservationId: session } },
    "",
    "/settings/billing?reservation=" + usageRow.reservation_id,
  );
  render(<App />);
  expect(await screen.findByText("没有匹配的调用记录")).toBeVisible();
  expect(screen.queryByRole("link", { name: "返回任务详情" })).toBeNull();
});

it("账单普通查询与两种来源独立，恢复保留缓存页且不串用待搜索词", async () => {
  const user = userEvent.setup();
  const calls: string[] = [];
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      const params = new URL(request.url).searchParams;
      const keyword = params.get("q") ?? "";
      calls.push(keyword);
      const more = keyword === "之前" && !params.has("cursor");
      return HttpResponse.json({
        items: [{ ...usageRow, content_title: params.has("cursor") ? "之前的第二页" : "第一页" }],
        total_count: keyword === "之前" ? 11 : 1,
        next_cursor: more ? "second" : null,
      });
    }),
  );
  const go = (type: string) => {
    window.history.pushState({}, "", "/settings/billing?from=notice&" + type + "=" + taskId);
    fireEvent.popState(window);
  };
  window.history.replaceState({}, "", "/settings/billing?tab=calls");
  render(<App />);
  const search = () => screen.getByLabelText("搜索调用记录");
  await screen.findByRole("table", { name: "调用记录" }, { timeout: 5000 });
  fireEvent.change(search(), { target: { value: "之前" } });
  await user.click(await screen.findByRole("button", { name: "下一页" }));
  await screen.findByText("之前的第二页");
  go("task");
  await screen.findByRole("button", { name: "移除任务范围" });
  expect(search()).toHaveValue("");
  fireEvent.change(search(), { target: { value: "当前任务" } });
  await waitFor(() => expect(calls.at(-1)).toBe(taskId + " 当前任务"));
  go("reservation");
  await screen.findByRole("button", { name: "移除预留范围" });
  expect(search()).toHaveValue("");
  fireEvent.change(search(), { target: { value: "新预留" } });
  await user.click(screen.getByRole("button", { name: "恢复之前的筛选" }));
  expect(search()).toHaveValue("之前");
  expect(await screen.findByText("之前的第二页")).toBeVisible();
  expect(window.location.search).toBe("?from=notice");
  expect(calls).not.toContain("当前任务");
  expect(calls).not.toContain(taskId + " 之前");
  expect(calls).not.toContain("新预留");
});

it("同一编号在任务、预留和普通搜索中分开核验，移除来源后可正常搜索", async () => {
  const user = userEvent.setup();
  const queries: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      queries.push(new URL(request.url).searchParams.get("q"));
      return HttpResponse.json({ items: [usageRow], total_count: 1, next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/settings/billing?task=" + taskId);
  render(<App />);
  const region = within(await screen.findByRole("region", { name: "调用记录" }));
  expect(await region.findByRole("link", { name: /定位调用/ })).toBeVisible();
  window.history.pushState({}, "", "/settings/billing?reservation=" + taskId);
  fireEvent.popState(window);
  expect(await region.findByRole("alert")).toHaveTextContent("调用记录与来源编号不匹配");
  expect(queries).toEqual([taskId, taskId]);
  expect(region.queryByText("共 1 笔")).toBeNull();
  expect(region.queryByRole("table")).toBeNull();
  expect(region.queryByRole("link")).toBeNull();
  await user.click(region.getByRole("button", { name: "移除预留范围" }));
  await region.findByRole("table");
  fireEvent.change(region.getByLabelText("搜索调用记录"), { target: { value: taskId } });
  await waitFor(() => expect(queries).toEqual([taskId, taskId, null, taskId]));
  expect(await region.findByRole("link", { name: /定位调用/ })).toBeVisible();
});

it("任务范围拒绝错填的预留编号和无归属记录，重试后只显示核验一致的结果", async () => {
  const user = userEvent.setup();
  const id = usageRow.reservation_id;
  const scope = "?task=" + id;
  let items = [usageRow];
  server.use(
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({ items, total_count: items.length, next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/settings/billing" + scope);
  render(<App />);
  const region = within(await screen.findByRole("region", { name: "调用记录" }));
  expect(await region.findByRole("alert")).toHaveTextContent("调用记录与来源编号不匹配");
  expect(region.queryByRole("table")).toBeNull();
  const match = { ...usageRow, task_id: id, reservation_id: session };
  items = [match, { ...usageRow, task_id: null }];
  await user.click(region.getByRole("button", { name: "重试调用记录" }));
  await waitFor(() => expect(region.getByRole("button", { name: "重试调用记录" })).toBeEnabled());
  expect(region.queryByRole("table")).toBeNull();
  expect(region.queryByText("共 2 笔")).toBeNull();
  expect(region.queryByRole("link")).toBeNull();
  items = [match];
  await user.click(region.getByRole("button", { name: "重试调用记录" }));
  expect(await region.findByRole("link", { name: /定位调用/ })).toHaveAttribute(
    "href",
    "/tasks/" + id,
  );
  expect(region.queryByRole("alert")).toBeNull();
  expect(location.search).toBe(scope);
});

it("合法编号不区分十六进制大小写，按预留定位时允许尚未关联任务的记录", async () => {
  const id = "ABCDEF12-ABCD-4ABC-8ABC-ABCDEF123456";
  const queries: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      queries.push(new URL(request.url).searchParams.get("q"));
      return HttpResponse.json({
        items: [{ ...usageRow, reservation_id: id, task_id: null, task_kind: null }],
        total_count: 1,
        next_cursor: null,
      });
    }),
  );
  window.history.replaceState({}, "", "/settings/billing?reservation=" + id.replace("ABC", "abc"));
  render(<App />);
  const region = within(await screen.findByRole("region", { name: "调用记录" }));
  expect(await region.findByText("未关联任务")).toBeVisible();
  expect(queries).toEqual([id.toLowerCase()]);
  expect(region.queryByRole("link")).toBeNull();
  expect(region.queryByRole("alert")).toBeNull();
});

it("续页发现其他任务后撤下所有已加载页、总数和分页，刷新失败不恢复旧行", async () => {
  const user = userEvent.setup();
  let retry = false;
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      if (retry) return HttpResponse.json({}, { status: 400 });
      const next = new URL(request.url).searchParams.has("cursor");
      return HttpResponse.json({
        items: next ? [{ ...usageRow, task_id: session, reservation_id: version }] : [usageRow],
        total_count: 11,
        next_cursor: next ? null : "second",
      });
    }),
  );
  window.history.replaceState({}, "", "/settings/billing?task=" + taskId);
  render(<App />);
  const region = within(await screen.findByRole("region", { name: "调用记录" }));
  await region.findByText("共 11 笔");
  await user.click(region.getByRole("button", { name: "下一页" }));
  expect(await region.findByRole("alert")).toHaveTextContent("调用记录与来源编号不匹配");
  retry = true;
  await user.click(region.getByRole("button", { name: "重试调用记录" }));
  await waitFor(() => expect(region.getByRole("button", { name: "重试调用记录" })).toBeEnabled());
  expect(region.queryByText("共 11 笔")).toBeNull();
  expect(region.queryByRole("table")).toBeNull();
  expect(region.queryByRole("link")).toBeNull();
  expect(region.queryByRole("navigation")).toBeNull();
  expect(region.getByRole("button", { name: "移除任务范围" })).toBeVisible();
});

const taskCall: ApiSchemas["TaskCall"] = {
  id: usageRow.reservation_id,
  run_id: version,
  attempt_no: 3,
  created_at: usageRow.created_at,
  provider: usageRow.provider,
  model_id: usageRow.model_id,
  model_version: null,
  service: "asr",
  tool: null,
  state: "settled",
  amount: usageRow.actual_amount,
  currency: "CNY",
  estimated: false,
  input_tokens: 0,
  output_tokens: 0,
  audio_seconds: "61.125",
  pages: null,
};

function installCallTest(calls: (cursor: string | null) => Response | Promise<Response>) {
  const endpoint = "*/api/v1/tasks/" + taskId;
  const empty = { items: [], total_count: 0, next_cursor: null };
  server.use(
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({ items: [usageRow], total_count: 1, next_cursor: null }),
    ),
    http.get(endpoint, () =>
      HttpResponse.json({
        ...taskFixture,
        kind: "live_segment.asr",
        context: { live_session_id: session },
      }),
    ),
    http.get(endpoint + "/attempts", () => HttpResponse.json(empty)),
    http.get(endpoint + "/trace", ({ request }) => {
      const params = new URL(request.url).searchParams;
      return params.get("section") === "calls"
        ? calls(params.get("cursor"))
        : HttpResponse.json(empty);
    }),
  );
  window.history.replaceState({}, "", "/settings/billing?tab=calls");
  render(<App />);
}

it("账单定位到第二页已结算调用，精确展开并还焦，关闭后能返回直播，手动重开不重复定位", async () => {
  const user = userEvent.setup();
  const path = "/tasks/" + taskId + "?from=live&live_session_id=" + session;
  useLayoutStore.setState({ tabs: [{ path, title: "任务详情" }] });
  installCallTest((cursor) =>
    HttpResponse.json({
      items: cursor ? [taskCall] : [{ ...taskCall, id: template, attempt_no: 4 }],
      total_count: 11,
      next_cursor: cursor ? null : "page-2",
    }),
  );
  await user.click(await screen.findByRole("link", { name: /定位调用/ }));
  const hit = await screen.findByText(/账单对应调用 · 第 3 次尝试/);
  expect(hit).toHaveFocus();
  expect(window.location.pathname + window.location.search).toBe(path);
  expect(screen.getByRole("link", { name: "查看该笔预留" })).toHaveAttribute(
    "href",
    "/settings/billing?reservation=" + usageRow.reservation_id,
  );
  await user.keyboard("{Escape}");
  await user.click(await screen.findByRole("button", { name: "更多详情" }));
  await screen.findByRole("dialog", { name: "更多详情" });
  expect(screen.queryByText(/账单对应调用/)).toBeNull();
  await user.keyboard("{Escape}");
  expect(await screen.findByRole("link", { name: "返回直播" })).toHaveAttribute(
    "href",
    "/live/" + session,
  );
  await user.click(screen.getByRole("link", { name: "返回账单" }));
  const original = await screen.findByRole("link", { name: /定位调用/ });
  await waitFor(() => expect(original).toHaveFocus());
  expect(window.location.pathname).toBe("/settings/billing");
});

it.each(["missing", "repeat", "cap"])(
  "调用定位遇到 %s 时明确降级，不能选中同模型同金额的其他请求",
  async (type) => {
    const cursors: (string | null)[] = [];
    installCallTest((cursor) => {
      cursors.push(cursor);
      return HttpResponse.json({
        items: [{ ...taskCall, id: template }],
        total_count: 111,
        next_cursor:
          type === "missing" ? null : type === "repeat" ? "same" : String(cursors.length),
      });
    });
    await userEvent.click(await screen.findByRole("link", { name: /定位调用/ }));
    expect(
      await screen.findByText(type === "missing" ? /没有可见的匹配调用/ : /已停止自动翻页/),
    ).toBeVisible();
    expect(screen.queryByText(/账单对应调用/)).toBeNull();
    expect(cursors).toHaveLength(type === "missing" ? 1 : type === "repeat" ? 2 : 10);
  },
);

it("自动定位时手动操作不再跳页，迟到调用不抢焦点", async () => {
  let finish: (() => void) | undefined;
  const second = new Promise<void>((resolve) => {
    finish = resolve;
  });
  let waiting = false;
  installCallTest(async (cursor) => {
    if (cursor) {
      waiting = true;
      await second;
    }
    return HttpResponse.json({
      items: [cursor ? taskCall : { ...taskCall, id: template }],
      total_count: 11,
      next_cursor: cursor ? null : "next",
    });
  });
  await userEvent.click(await screen.findByRole("link", { name: /定位调用/ }));
  await waitFor(() => expect(waiting).toBe(true));
  fireEvent.wheel(window);
  expect(await screen.findByText(/已停止自动定位/)).toBeVisible();
  finish?.();
  await waitFor(() => expect(screen.getByRole("button", { name: "下一页" })).toBeEnabled());
  expect(screen.queryByText(/账单对应调用/)).toBeNull();
  expect(screen.getByText(/第 1 \/ 2 页/)).toBeVisible();
});

it("账单失权后不得再用缓存定位调用，后续断网也不能恢复旧记录", async () => {
  let status = 200;
  server.use(
    http.get("*/api/v1/external-services/usage", () =>
      HttpResponse.json({ items: [usageRow], total_count: 1, next_cursor: null }, { status }),
    ),
  );
  window.history.replaceState({}, "", "/settings/billing?tab=calls");
  render(<App />);
  const user = userEvent.setup();
  expect(await screen.findByRole("link", { name: /定位调用/ })).toBeVisible();
  status = 403;
  await user.click(screen.getByRole("button", { name: "刷新记录" }));
  expect(await screen.findByText("调用记录读取失败")).toBeVisible();
  expect(screen.queryByRole("link", { name: /定位调用/ })).toBeNull();
  status = 503;
  await user.click(screen.getByRole("button", { name: "重试调用记录" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "重试调用记录" })).toBeEnabled(), {
    timeout: 5000,
  });
  expect(screen.queryByText("盘后复盘")).toBeNull();
  status = 200;
  await user.click(screen.getByRole("button", { name: "重试调用记录" }));
  expect(await screen.findByRole("link", { name: /定位调用/ })).toBeVisible();
});

it("只有同一任务和有效预留组成的定位参数可以打开调用明细", () => {
  const state = { billingTaskId: taskId, billingReservationId: usageRow.reservation_id };
  expect(billingCall(state, taskId)).toBe(usageRow.reservation_id);
  expect(billingCall(state, session)).toBeNull();
  expect(billingCall({ ...state, billingReservationId: "unknown" }, taskId)).toBeNull();
  expect(billingCall({ ...state, next: "/tasks" }, taskId)).toBeNull();
});

it("续读调用失去权限后移除旧页，不错误标记为已定位", async () => {
  installCallTest((cursor) =>
    cursor
      ? HttpResponse.json({}, { status: 403 })
      : HttpResponse.json({
          items: [{ ...taskCall, id: template, state: "unknown" }],
          total_count: 11,
          next_cursor: "next",
        }),
  );
  await userEvent.click(await screen.findByRole("link", { name: /定位调用/ }));
  await screen.findByText("外部服务调用明细读取失败");
  expect(screen.queryByText(/账单对应调用/)).toBeNull();
  expect(screen.queryByRole("link", { name: "查看该笔预留" })).toBeNull();
  expect(screen.queryByText(/共 11 条调用记录/)).toBeNull();
});
it.each([false, true])("定位请求失败后显式重试重新核对预留（续页 %s）", async (nextPage) => {
  let fail = true;
  const user = userEvent.setup();
  installCallTest((cursor) => {
    if (nextPage && !cursor)
      return HttpResponse.json({
        items: [{ ...taskCall, id: template }],
        total_count: 11,
        next_cursor: "next",
      });
    if (fail) return HttpResponse.json({ title: "请稍后重试" }, { status: 403 });
    return HttpResponse.json({
      items: [taskCall],
      total_count: nextPage ? 11 : 1,
      next_cursor: null,
    });
  });
  await user.click(await screen.findByRole("link", { name: /定位调用/ }));
  expect(await screen.findByText(/未能核对该笔调用/)).toBeVisible();
  expect(screen.queryByText(/账单对应调用/)).toBeNull();
  fail = false;
  await user.click(screen.getByRole("button", { name: "重试外部服务调用明细" }));
  expect(await screen.findByText(/账单对应调用 · 第 3 次尝试/)).toHaveFocus();
  expect(screen.queryByText(/未能核对该笔调用/)).toBeNull();
});

it("汇总按入账日期和币种分列，明细按调用日分组，待对账不当作零或扣款", async () => {
  const user = userEvent.setup();
  const item = {
    ...usageRow,
    purpose: "business",
    live_session_id: session,
    live_started_at: usageRow.created_at,
    attempt_no: 2,
    runtime_revision: 7,
    price_versions: ["asr-202612"],
    settled_at: "2026-12-21T16:05:00Z",
    cost_sources: [{ source: "estimated", amount: "0.0067" }],
  };
  const total = {
    calls: 11,
    settled: 10,
    amount: "0.067",
    currency: "CNY",
    pending: 0,
    unknown: 1,
    purpose: "business",
    tokens: 27,
    cache_hit_tokens: 7,
    cache_miss_tokens: 3,
    audio_seconds: "611.25",
    cost_sources: [{ source: "estimated", amount: "0.067" }],
  };
  const requests: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/external-services", () =>
      HttpResponse.json({
        ...externalServicesFixture,
        as_of: "2026-12-21T16:10:00Z",
        pending_calls: 2,
        unknown_calls: 1,
        settlements: [
          { period: "day", currency: "CNY", amount: "0.0067", cost_sources: item.cost_sources },
          { period: "month", currency: "CNY", amount: "0.067", cost_sources: total.cost_sources },
          { period: "month", currency: "USD", amount: "1.23", cost_sources: [] },
        ],
      }),
    ),
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      if (params.get("state") === "unknown")
        return HttpResponse.json({
          items: [{ ...usageRow, state: "unknown", actual_amount: "999.99" }],
          total_count: 1,
          next_cursor: null,
          totals: [{ ...total, calls: 1, settled: 0, amount: null, cost_sources: [] }],
        });
      return HttpResponse.json({
        items: [item],
        total_count: 11,
        next_cursor: "p2",
        totals: [total],
        groups: params.get("group_by")
          ? [{ ...total, group_name: "retry", group_id: "retry" }]
          : [],
        groups_truncated: params.has("group_by"),
      });
    }),
  );
  window.history.replaceState({}, "", "/settings/billing");
  render(<App />);
  const summary = within(await screen.findByRole("region", { name: "用量与费用" }));
  expect(summary.getByText(/已结算 · 2026.12.22/)).toBeVisible();
  expect(summary.getByText("待对账 1 笔")).toBeVisible();
  expect(summary.getByText("在途 2 笔")).toBeVisible();
  expect(summary.getByText(/1.23/)).toBeVisible();
  await user.click(screen.getByText("更多统计"));
  const breakdown = within(await screen.findByRole("region", { name: "费用构成" }));
  expect(await breakdown.findByText(/共 11 笔 · 已结算 10 笔/)).toBeVisible();
  expect(breakdown.getByText(/缓存命中 7 · 未命中 3/)).toBeVisible();
  await user.click(summary.getByRole("button", { name: "费用提醒" }));
  const daily = summary.getByLabelText("今日提醒线（CNY）");
  const month = summary.getByLabelText("本月提醒线（USD）");
  const apply = summary.getByRole("button", { name: "保存提醒" });
  await user.type(daily, "0");
  expect(apply).toBeDisabled();
  await user.type(daily, ".00670001");
  await user.type(month, "1.23");
  await user.click(summary.getByRole("switch", { name: "有待对账时提醒" }));
  await user.click(apply);
  const alert = await screen.findByRole("link", {
    name: /费用提醒 · 本月 USD 已达到提醒线，.*1 笔待对账/,
  });
  expect(alert).toHaveAttribute("href", "/settings/billing");
  expect(summary.queryByText(/今日 CNY 已达到/)).toBeNull();
  await user.click(summary.getByRole("button", { name: "费用提醒" }));
  await user.clear(summary.getByLabelText("今日提醒线（CNY）"));
  await user.clear(summary.getByLabelText("本月提醒线（USD）"));
  await user.click(summary.getByRole("switch", { name: "有待对账时提醒" }));
  await user.click(summary.getByRole("button", { name: "保存提醒" }));
  expect(screen.queryByRole("link", { name: /费用提醒 ·/ })).toBeNull();
  const grouping = breakdown.getByLabelText("费用分组");
  await user.selectOptions(grouping, "attempt");
  expect(await breakdown.findByText(/重试 · 业务调用/)).toBeVisible();
  expect(breakdown.getByText(/仅展示前 30 组/)).toBeVisible();
  expect(grouping).toHaveFocus();
  await user.click(screen.getByRole("button", { name: "调用明细" }));
  await user.click(await screen.findByText("查看筛选范围合计与分组"));
  const calls = within(screen.getByRole("region", { name: "费用构成" }));
  await user.selectOptions(calls.getByLabelText("费用分组"), "attempt");
  expect(await calls.findByText(/重试 · 业务调用/)).toBeVisible();
  await user.click(await screen.findByRole("button", { name: /计价明细/ }));
  const evidence = within(await screen.findByRole("dialog", { name: "计价明细" }));
  expect(evidence.getByText("asr-202612")).toBeVisible();
  expect(evidence.getByText("V7")).toBeVisible();
  expect(evidence.getByText(/第 2 次尝试/)).toBeVisible();
  expect(evidence.getByText(/未取得扣款凭证/)).toBeVisible();
  for (const name of ["场次编号", "预留编号", "任务编号"]) {
    expect(evidence.getByRole("button", { name: "复制" + name })).toBeVisible();
  }
  await user.click(evidence.getByRole("button", { name: "复制任务编号" }));
  expect(await navigator.clipboard.readText()).toBe(taskId);
  await user.keyboard("{Escape}");
  await user.click(screen.getByRole("button", { name: "在当前范围查待对账" }));
  expect(await screen.findByText("金额未确认")).toBeVisible();
  expect(screen.getByLabelText("结算状态")).toHaveFocus();
  expect(calls.getByText("暂无已结算金额")).toBeVisible();
  expect(screen.queryByText(/999.99/)).toBeNull();
  expect(requests.at(-1)?.get("group_by")).toBe("attempt");
  expect(requests.at(-1)?.get("state")).toBe("unknown");
});

it("按场次分组展示整场有效音频小时，只对有依据的业务费用折算", async () => {
  const user = userEvent.setup();
  const group = {
    purpose: "business",
    currency: "CNY",
    group_name: "午间场",
    group_id: session,
    calls: 3,
    settled: 3,
    pending: 0,
    unknown: 0,
    amount: "0.13",
    cost_sources: [],
    audio_hourly_cost: {
      amount: "0.26000000",
      report_revision: 2,
      audio_seconds: "1800",
      partial: true,
    },
  };
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) =>
      HttpResponse.json({
        items: [usageRow],
        total_count: 3,
        next_cursor: null,
        totals: [group],
        groups: new URL(request.url).searchParams.get("group_by") === "content" ? [group] : [],
      }),
    ),
  );
  window.history.replaceState({}, "", "/settings/billing");
  render(<App />);
  await user.click(await screen.findByText("更多统计"));
  const grouping = await screen.findByLabelText("费用分组");
  await user.selectOptions(grouping, "content");
  expect(
    await screen.findByText(/每有效音频小时 ¥0.26 · 整场报告 V2 · 音频 30 分/),
  ).toHaveTextContent("材料不完整");
  expect(screen.getByText(/重试不重复计算时长/)).toBeVisible();
});

it("待核实费用锁定未知状态，混入已结算记录时收起整组并允许重新核对", async () => {
  const user = userEvent.setup();
  const states: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      states.push(new URL(request.url).searchParams.get("state"));
      const items = states.length === 1 ? [usageRow] : [];
      return HttpResponse.json({ items, total_count: items.length, next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/settings/billing?tab=unknown");
  render(<App />);
  expect(await screen.findByText("记录包含其他结算状态，请重新核对。")).toBeVisible();
  expect(screen.queryByText("盘后复盘")).toBeNull();
  expect(screen.queryByLabelText("结算状态")).toBeNull();
  await user.click(screen.getByRole("button", { name: "重试调用记录" }));
  expect(await screen.findByText("暂无待核实费用。")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "调用明细" }));
  expect(await screen.findByLabelText("结算状态")).toBeVisible();
  await waitFor(() => expect(states).toEqual(["unknown", "unknown", null]));
});

it("概览按日趋势使用全范围汇总，缺金额与已结算零分开，币种和评测分开", async () => {
  const user = userEvent.setup();
  let group: string | null = null;
  server.use(
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      group = new URL(request.url).searchParams.get("group_by");
      return HttpResponse.json({
        items: [],
        totals: [],
        total_count: 0,
        next_cursor: null,
        groups:
          group === "day"
            ? [
                {
                  group_id: "2026-12-28",
                  group_name: "2026-12-28",
                  currency: "CNY",
                  purpose: "business",
                  amount: null,
                },
                {
                  group_id: "2026-12-27",
                  group_name: "2026-12-27",
                  currency: "CNY",
                  purpose: "business",
                  amount: "0",
                },
                {
                  group_id: "2026-12-28",
                  group_name: "2026-12-28",
                  currency: "USD",
                  purpose: "evaluation",
                  amount: "3.12",
                },
              ]
            : [],
        groups_truncated: true,
      });
    }),
  );
  window.history.replaceState({}, "", "/settings/billing");
  render(<App />);
  await user.click(await screen.findByText("更多统计"));
  const analysis = within(await screen.findByRole("region", { name: "费用构成" }));
  await user.selectOptions(analysis.getByLabelText("费用分组"), "day");
  expect(await analysis.findByText("2026-12-28 · 评测调用 · USD")).toBeVisible();
  expect(analysis.getByText("2026-12-28 · 业务调用 · CNY").parentElement).toHaveTextContent(
    "暂无已结算金额",
  );
  expect(analysis.getByText("2026-12-27 · 业务调用 · CNY").parentElement).toHaveTextContent("¥0");
  expect(analysis.getByText(/仅展示最近 30 组/)).toBeVisible();
  expect(group).toBe("day");
});

it("按北京时间日期展开用途，只显示所属币种与业务阶段，切换日期不残留旧账单", async () => {
  const user = userEvent.setup();
  const calls: URLSearchParams[] = [];
  const item = {
    ...usageRow,
    task_stage: "live_segment.asr",
    purpose: "business",
    price_versions: ["单价版本甲"],
  };
  const total = {
    purpose: "business",
    currency: "CNY",
    calls: 1,
    settled: 1,
    pending: 0,
    unknown: 0,
    amount: "0.0067",
    tokens: 0,
    audio_seconds: "61.125",
    cost_sources: [],
  };
  let wrong = false;
  server.use(
    http.get("*/api/v1/external-services", () =>
      HttpResponse.json({ ...externalServicesFixture, as_of: "2026-12-20T16:01:00Z" }),
    ),
    http.get("*/api/v1/external-services/usage", ({ request }) => {
      const params = new URL(request.url).searchParams;
      calls.push(params);
      return HttpResponse.json({
        items: [wrong ? { ...item, currency: "USD" } : item],
        total_count: 1,
        next_cursor: null,
        totals: [total],
        groups: [{ ...total, group_id: "live_segment.asr", group_name: "live_segment.asr" }],
      });
    }),
  );
  window.history.replaceState({}, "", "/settings/billing");
  render(<App />);
  const row = () => screen.findByRole("button", { name: /语音转写.*1 笔/ });
  await user.click(await row());
  await user.click(await screen.findByText("测试博主 · 盘后复盘"));
  expect(screen.getByText(/计价版本 · 单价版本甲/)).toBeVisible();
  expect(Object.fromEntries(calls.at(-1) ?? [])).toMatchObject({
    purpose: "business",
    stage: "live_segment.asr",
    state: "settled",
    currency: "CNY",
    date_from: "2026-12-21",
    date_to: "2026-12-21",
  });
  wrong = true;
  await user.selectOptions(screen.getByLabelText("费用日期范围"), "近 7 天");
  expect(screen.queryByText(/计价版本 · 单价版本甲/)).toBeNull();
  await user.click(await row());
  expect(await screen.findByText(/明细范围不一致/)).toBeVisible();
  expect(screen.queryByText("测试博主 · 盘后复盘")).toBeNull();
  expect(calls.at(-1)?.get("date_from")).toBe("2026-12-15");
});
