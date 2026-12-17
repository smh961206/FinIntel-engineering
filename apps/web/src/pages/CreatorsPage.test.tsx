import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";

import { App } from "../App";
import type { Account, Creator } from "../api/creators";
import { credentialPageFixture, healthFixture, sessionFixture } from "../test/fixtures";
import { server } from "../test/server";

const creator: Creator = {
  id: "00000000-0000-4000-8000-000000000021",
  name: "海风",
  active: true,
  live_platform: null,
  created_at: "2026-12-15T00:00:00Z",
  revision: 0,
};
const account: Account = {
  id: "00000000-0000-4000-8000-000000000031",
  creator_id: creator.id,
  platform: "douyin",
  external_id: "sec-test",
  profile_url: "https://www.douyin.com/user/sec-test",
  revision: 3,
  room_id: null,
  web_rid: null,
  room_binding_revision: 3,
  room_id_source: null,
  room_checked_at: null,
  live_status: "UNKNOWN",
  room_error_code: null,
  room_binding_state: "UNRESOLVED",
  platform_user_id: "144",
  live_enabled: false,
  publication_enabled: true,
};
const base = "*/api/v1/creators";
const profile = base + "/" + creator.id;

it("创建档案在响应丢失后复用幂等键，编辑只提交名称", async () => {
  const user = userEvent.setup();
  const keys: (string | null)[] = [];
  let item = creator;
  server.use(
    http.get(base, () => HttpResponse.json({ items: [], next_cursor: null })),
    http.post(base, async ({ request }) => {
      keys.push(request.headers.get("Idempotency-Key"));
      expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
      expect(await request.json()).toEqual({ name: "海风", active: true });
      return keys.length === 1 ? HttpResponse.error() : HttpResponse.json(item);
    }),
    http.get(profile, () => HttpResponse.json(item)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.patch(profile, async ({ request }) => {
      expect(request.headers.get("If-Match")).toBe('"creator-revision-0"');
      expect(await request.json()).toEqual({ name: "海风研究" });
      item = { ...item, name: "海风研究", revision: 1 };
      return HttpResponse.json(item);
    }),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "添加博主" }));
  await user.type(await screen.findByRole("textbox", { name: "博主名称" }), "海风");
  const add = screen.getByRole("button", { name: "创建档案" });
  await user.click(add);
  await screen.findByRole("alert");
  await user.click(add);
  expect(await screen.findByText("尚未绑定平台账号")).toBeVisible();
  expect(screen.queryByRole("button", { name: "核验并绑定" })).not.toBeInTheDocument();
  expect(keys[0]).toBeTruthy();
  expect(keys).toEqual([keys[0], keys[0]]);
  await user.click(screen.getByRole("button", { name: "编辑博主名称" }));
  await user.type(screen.getByRole("textbox", { name: "博主名称" }), "研究");
  await user.click(screen.getByRole("button", { name: "保存名称" }));
  expect(await screen.findByRole("heading", { name: "海风研究" })).toBeVisible();
});

it("直播平台和作品独立设置，房间标识只读", async () => {
  const user = userEvent.setup();
  let item = creator;
  let row = account;
  server.use(
    http.get(profile, () => HttpResponse.json(item)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
    http.patch(profile + "/live-platform", async ({ request }) => {
      expect(await request.json()).toEqual({ account_id: account.id });
      item = { ...item, live_platform: "douyin", revision: 1 };
      row = { ...row, live_enabled: true, revision: 4 };
      return HttpResponse.json(item);
    }),
    http.patch("*/api/v1/accounts/" + account.id, async ({ request }) => {
      expect(request.headers.get("If-Match")).toBe('"account-revision-4"');
      expect(await request.json()).toEqual({ publication_enabled: false });
      row = { ...row, publication_enabled: false, revision: 5 };
      return HttpResponse.json(row);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  expect(await screen.findByText(/暂无标识/)).toBeVisible();
  expect(screen.getByText("暂未检查")).toBeVisible();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  const settings = within(screen.getByRole("group", { name: "抖音监控设置" }));
  const live = settings.getByRole("button", { name: "选为直播平台" });
  expect(live).toHaveAttribute("aria-pressed", "false");
  await user.click(live);
  expect(await settings.findByRole("button", { name: "关闭直播监控" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getAllByText("直播监控")).toHaveLength(1);
  expect(within(screen.getByRole("article")).getByText("直播平台")).toBeVisible();
  const checkbox = screen.getByRole("checkbox", { name: "抖音作品监控" });
  await waitFor(() => expect(checkbox).toBeEnabled());
  await user.click(checkbox);
  await waitFor(() => expect(checkbox).not.toBeChecked());
  expect(row.live_enabled).toBe(true);
});

it("按平台对齐监控状态和检查时间，点击对应账号定位到档案卡片", async () => {
  const second = {
    ...account,
    id: "00000000-0000-4000-8000-000000000032",
    platform: "bilibili",
    live_enabled: true,
    room_id: "55",
    room_binding_state: "VERIFIED",
    room_error_code: "NETWORK_UNKNOWN",
    room_checked_at: "2026-12-17T01:00:00Z",
  };
  server.use(
    http.get(base, () =>
      HttpResponse.json({
        items: [{ ...creator, live_platform: "bilibili" }],
        accounts: [account, second],
        next_cursor: null,
      }),
    ),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  const record = within(await screen.findByRole("article", { name: "海风" }));
  const bili = record.getByRole("link", { name: /B站/ });
  const dy = record.getByRole("link", { name: /抖音/ });
  expect(bili).toHaveTextContent("已选用");
  expect(bili).toHaveTextContent("检查异常");
  expect(bili).toHaveTextContent("2026/12/17 09:00:00");
  expect(dy).toHaveTextContent("未选用");
  expect(dy).not.toHaveTextContent("检查异常");
  expect(dy).toHaveTextContent("暂未检查");
  for (const row of [bili, dy]) {
    expect(row.querySelectorAll('svg[viewBox="0 0 36 36"]')).toHaveLength(1);
    expect(row).toHaveTextContent("已开启");
  }
  server.use(
    http.get(profile, () => HttpResponse.json({ ...creator, live_platform: "bilibili" })),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({ items: [account, second], next_cursor: null }),
    ),
  );
  await userEvent.setup().click(bili);
  await waitFor(() => expect(document.getElementById("account-" + second.id)).toHaveFocus());
});

it("未开启监控时仍可查看已绑定平台", async () => {
  server.use(
    http.get(base, () =>
      HttpResponse.json({
        items: [creator],
        accounts: [{ ...account, publication_enabled: false }],
        next_cursor: null,
      }),
    ),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  const row = await screen.findByRole("link", { name: /抖音/ });
  expect(within(row).getAllByText("未开启")).toHaveLength(2);
  expect(row).toHaveTextContent(account.external_id);
});

it("授权通道仅提交主页，绑定后按账号版本刷新房间", async () => {
  let rows: Account[] = [];
  const user = userEvent.setup();
  server.use(
    http.get("*/api/v1/credentials", () =>
      HttpResponse.json({
        items: credentialPageFixture.items.map((item) => ({
          ...item,
          state: "valid",
          reusable: true,
          requires_scan: false,
          error_code: null,
        })),
        next_cursor: null,
      }),
    ),
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: rows, next_cursor: null })),
    http.post(profile + "/accounts", async ({ request }) => {
      expect(request.headers.get("Idempotency-Key")).toBeTruthy();
      expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
      expect(await request.json()).toEqual({
        platform: "douyin",
        profile_url: account.profile_url,
        live_enabled: false,
        publication_enabled: true,
      });
      rows = [account];
      return HttpResponse.json(account);
    }),
    http.post("*/api/v1/accounts/" + account.id + "/room-binding/refresh", ({ request }) => {
      expect(request.headers.get("If-Match")).toBe('"account-revision-3"');
      rows = [{ ...account, web_rid: "222", room_binding_state: "VERIFIED", revision: 4 }];
      return HttpResponse.json(rows[0]);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  await user.selectOptions(await screen.findByRole("combobox", { name: "平台" }), "douyin");
  const input = screen.getByLabelText("博主主页地址");
  await user.type(input, "https://live.douyin.com/222");
  const submit = screen.getByRole("button", { name: "核验并绑定" });
  expect(submit).toBeDisabled();
  await user.clear(input);
  await user.type(input, account.profile_url);
  await user.click(submit);
  await user.click(await screen.findByRole("button", { name: "重新解析直播间" }));
  expect(await screen.findByText(/已绑定 222/)).toBeVisible();
});

it.each([
  ["LIVE", "直播中"],
  ["OFFLINE", "未开播"],
  ["UNKNOWN", "未知"],
] as const)("长期地址已绑定，单独显示上次检查结果 %s", async (status, label) => {
  const row: Account = {
    ...account,
    web_rid: "222",
    room_binding_state: "VERIFIED",
    room_checked_at: "2026-12-17T00:05:10Z",
    live_status: status,
    room_error_code: status === "UNKNOWN" ? "NETWORK_UNKNOWN" : null,
  };
  server.use(
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  expect(await screen.findByText(/已绑定 222/)).toBeVisible();
  expect(screen.getByText("上次检查时" + label)).toBeVisible();
  expect(screen.getByText(/08:05:10（北京时间）/)).toBeVisible();
  if (status === "UNKNOWN") expect(screen.getByText(/NETWORK_UNKNOWN/)).toBeVisible();
});

it("离线预览可展开绑定入口，模拟授权不能提交真实主页", async () => {
  const user = userEvent.setup();
  let writes = 0;
  server.use(
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.post(profile + "/accounts", () => {
      writes++;
      return HttpResponse.error();
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "添加平台账号" }));
  expect(screen.getByText(/右下角的授权状态为模拟数据/)).toBeVisible();
  await user.type(screen.getByLabelText("博主主页地址"), "https://space.bilibili.com/123{Enter}");
  const submit = screen.getByRole("button", { name: "核验并绑定" });
  expect(submit).toBeDisabled();
  await user.click(submit);
  expect(writes).toBe(0);
});
it("有效授权仅解锁对应平台，切换到已过期平台后禁止提交", async () => {
  const user = userEvent.setup();
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  const input = await screen.findByLabelText("博主主页地址");
  await user.type(input, "https://space.bilibili.com/123");
  const submit = screen.getByRole("button", { name: "核验并绑定" });
  await waitFor(() => expect(submit).toBeEnabled());
  await user.selectOptions(screen.getByRole("combobox", { name: "平台" }), "douyin");
  await user.type(input, account.profile_url);
  expect(submit).toBeDisabled();
  expect(screen.getByText(/检查或重新授权抖音账号/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "平台授权" }));
  expect(await screen.findByRole("dialog", { name: "平台授权" })).toBeVisible();
  expect(screen.getAllByRole("article")[0]).toHaveAttribute(
    "data-testid",
    "platform-credential-douyin",
  );
  await user.keyboard("{Escape}");
  expect(input).toHaveValue(account.profile_url);
});

it("按账号 ID 搜索、筛选未绑定档案并一键重置", async () => {
  const user = userEvent.setup();
  const inactive = {
    ...creator,
    id: "00000000-0000-4000-8000-000000000022",
    name: "山林",
    active: false,
  };
  server.use(
    http.get(base, () =>
      HttpResponse.json({
        items: [creator, inactive],
        accounts: [account],
        next_cursor: null,
      }),
    ),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  const input = await screen.findByRole("textbox", { name: "搜索博主" });
  await user.type(input, "SEC-TEST");
  expect(await screen.findByRole("link", { name: /海风/ })).toBeVisible();
  expect(screen.queryByRole("link", { name: /山林/ })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "未绑定" }));
  expect(screen.getByText("没有匹配的博主")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "清除筛选" }));
  expect(input).toHaveValue("");
  await user.click(screen.getByRole("button", { name: "已停用" }));
  expect(screen.getByRole("link", { name: /山林/ })).toBeVisible();
  expect(screen.queryByRole("link", { name: /海风/ })).not.toBeInTheDocument();
});

it("编辑可用 Escape 放弃，停用必须确认，取消不写入", async () => {
  const user = userEvent.setup();
  let writes = 0;
  server.use(
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.patch(profile, () => {
      writes++;
      return HttpResponse.json(creator);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "编辑博主名称" }));
  expect(screen.getByRole("button", { name: "保存名称" })).toBeDisabled();
  await user.keyboard("草稿{Escape}");
  expect(screen.getByRole("heading", { name: "海风" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "停用博主" }));
  expect(screen.getByRole("button", { name: "确认停用" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "取消" }));
  expect(writes).toBe(0);
});

it("博主头像优先 B站，图片加载失败切到抖音，均不可用时保留首字", async () => {
  const bili = { ...account, platform: "bilibili", id: "00000000-0000-4000-8000-000000000033" };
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
        items: credentialPageFixture.items.map((c) => ({ ...c, state: "valid", reusable: true })),
      }),
    ),
    http.get(base, () =>
      HttpResponse.json({ items: [creator], accounts: [account, bili], next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  const row = await screen.findByRole("link", { name: /海风/ });
  const img = () => row.querySelector("img");
  const failImage = () => {
    const element = img();
    if (!element) throw new Error("未找到博主头像");
    fireEvent.error(element);
  };
  await waitFor(() =>
    expect(img()).toHaveAttribute("src", "/api/v1/accounts/" + bili.id + "/avatar"),
  );
  failImage();
  expect(img()).toHaveAttribute("src", "/api/v1/accounts/" + account.id + "/avatar");
  failImage();
  expect(img()).toBeNull();
  expect(within(row).getByText("海")).toBeVisible();
});
