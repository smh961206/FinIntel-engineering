import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, expect, it } from "vitest";

import { App } from "../App";
import { SessionProvider } from "../session/SessionProvider";
import { BatchManagement } from "./CreatorOperations";
import type { Account, Creator } from "../api/creators";
import { credentialPageFixture, healthFixture, sessionFixture } from "../test/fixtures";
import { server } from "../test/server";
import { tabIdentity, useLayoutStore } from "../stores/layoutStore";

beforeAll(async () => {
  await import("./CreatorsPage");
});

const creator: Creator = {
  delete_blocker: null,
  id: "00000000-0000-4000-8000-000000000021",
  name: "海风",
  active: true,
  live_platform: null,
  created_at: "2026-12-15T00:00:00Z",
  revision: 0,
};
const account: Account = {
  delete_blocker: null,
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
  await user.click(screen.getByRole("button", { name: "只建档案" }));
  await user.type(await screen.findByRole("textbox", { name: "博主名称" }), "海风");
  const add = screen.getByRole("button", { name: "创建档案" });
  await user.click(add);
  await screen.findByRole("alert");
  await user.click(add);
  expect(await screen.findByText("尚未绑定平台账号")).toBeVisible();
  expect(screen.getByRole("tab", { name: "博主详情 · 海风 · #00000000" })).toHaveTextContent(
    "博主详情 · 海风",
  );
  expect(screen.queryByRole("button", { name: "核验并绑定" })).not.toBeInTheDocument();
  expect(keys[0]).toBeTruthy();
  expect(keys).toEqual([keys[0], keys[0]]);
  await user.click(screen.getByRole("button", { name: "编辑博主名称" }));
  const dialog = screen.getByRole("dialog", { name: "修改博主名称" });
  expect(screen.getByText("海风", { selector: "h1" })).toBeInTheDocument();
  await user.type(within(dialog).getByRole("textbox", { name: "博主名称" }), "研究");
  await user.click(within(dialog).getByRole("button", { name: "保存名称" }));
  expect(await screen.findByRole("heading", { name: "海风研究" })).toBeVisible();
  expect(screen.queryByRole("dialog", { name: "修改博主名称" })).toBeNull();
  expect(
    await screen.findByRole("tab", { name: "博主详情 · 海风研究 · #00000000" }),
  ).toHaveTextContent("博主详情 · 海风研究");
  expect(screen.queryByRole("tab", { name: "博主详情 · 海风 · #00000000" })).toBeNull();
});

it("直播平台和作品独立设置，房间标识只读", async () => {
  const user = userEvent.setup();
  let item = creator;
  let row = account;
  server.use(
    http.get(profile, () => HttpResponse.json(item)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
    http.patch("*/api/v1/accounts/" + account.id, async ({ request }) => {
      const body = await request.json();
      if (body && typeof body === "object" && "live_enabled" in body) {
        expect(body).toEqual({ live_enabled: true });
        item = { ...item, live_platform: "douyin", revision: 1 };
        row = { ...row, live_enabled: true, revision: 4 };
        return HttpResponse.json(row);
      }
      expect(request.headers.get("If-Match")).toBe('"account-revision-4"');
      expect(body).toEqual({ publication_enabled: false });
      row = { ...row, publication_enabled: false, revision: 5 };
      return HttpResponse.json(row);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  expect(await screen.findByText("未绑定")).toBeVisible();
  expect(screen.queryByRole("region", { name: "直播自动处理" })).toBeNull();
  expect(screen.queryByText("暂未检查")).toBeNull();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  const settings = within(screen.getByRole("group", { name: "抖音监控设置" }));
  const live = settings.getByRole("button", { name: "开启直播监控" });
  expect(live).toHaveAttribute("aria-pressed", "false");
  await user.click(live);
  expect(await settings.findByRole("button", { name: "关闭直播监控" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getAllByText("直播监控")).toHaveLength(1);
  expect(screen.queryByText("直播平台")).toBeNull();
  expect(screen.getByRole("article").parentElement).toHaveClass("items-start");
  const checkbox = screen.getByRole("checkbox", { name: "抖音作品监控" });
  await waitFor(() => expect(checkbox).toBeEnabled());
  expect(checkbox).toBeChecked();
  expect(checkbox).toHaveAccessibleDescription("已保存设置，尚未启用采集");
  expect(settings.getByText("已保存设置，尚未启用采集")).toBeVisible();
  await user.click(checkbox);
  await waitFor(() => expect(checkbox).not.toBeChecked());
  expect(checkbox).toHaveAccessibleDescription("仅保存设置");
  expect(row.live_enabled).toBe(true);
});

it("另一平台正在录制时可独立开启并关闭本平台监控", async () => {
  const user = userEvent.setup();
  const sid = "00000000-0000-4000-8000-000000000088";
  const bili: Account = {
    ...account,
    id: "00000000-0000-4000-8000-000000000032",
    platform: "bilibili",
    live_enabled: true,
    active_session_id: sid,
    recording_session_id: sid,
  };
  let dy = account;
  const calls: boolean[] = [];
  server.use(
    http.get(profile, () =>
      HttpResponse.json({ ...creator, live_platform: "bilibili", active_session_id: sid }),
    ),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({ items: [bili, dy], next_cursor: null }),
    ),
    http.patch("*/api/v1/accounts/" + dy.id, async ({ request }) => {
      const body = (await request.json()) as { live_enabled: boolean };
      expect(request.headers.get("If-Match")).toBe(`"account-revision-${dy.revision}"`);
      calls.push(body.live_enabled);
      dy = { ...dy, live_enabled: body.live_enabled, revision: dy.revision + 1 };
      return HttpResponse.json(dy);
    }),
    http.put("*/api/v1/live-sessions/:id/recording-stop", () => {
      throw new Error("独立开关不得停止其他平台录制");
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  const dySettings = within(await screen.findByRole("group", { name: "抖音监控设置" }));
  const biliSettings = within(screen.getByRole("group", { name: "B站监控设置" }));
  await user.click(dySettings.getByRole("button", { name: "开启直播监控" }));
  const enabled = await dySettings.findByRole("button", { name: "关闭直播监控" });
  expect(enabled).toHaveAttribute("aria-pressed", "true");
  expect(biliSettings.getByRole("button", { name: "关闭直播监控" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await waitFor(() => expect(enabled).toBeEnabled());
  await user.click(enabled);
  expect(await dySettings.findByRole("button", { name: "开启直播监控" })).toBeVisible();
  expect(biliSettings.getByRole("button", { name: "关闭直播监控" })).toBeVisible();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(calls).toEqual([true, false]);
});

it("按平台对齐监控设置并隐藏检测时间，点击对应账号定位到档案卡片", async () => {
  const second = {
    ...account,
    id: "00000000-0000-4000-8000-000000000032",
    platform: "bilibili",
    external_id: "12345678",
    platform_nickname: "财经小站",
    profile_url: "https://space.bilibili.com/12345678",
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
        accounts: [{ ...account, douyin_handle: "sea.77" }, second],
        next_cursor: null,
      }),
    ),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  const record = within(await screen.findByRole("article", { name: "海风" }));
  expect(screen.queryByRole("button", { name: "批量管理" })).toBeNull();
  expect(screen.getByRole("button", { name: "添加博主" })).toBeVisible();
  const bili = record.getByRole("group", { name: /B站/ });
  const dy = record.getByRole("group", { name: /抖音/ });
  expect(bili).toHaveTextContent("UID · 12345678");
  expect(bili).toHaveTextContent("已开启");
  expect(bili).not.toHaveTextContent("检查异常");
  expect(bili).not.toHaveTextContent("2026/12/17 09:00:00");
  expect(screen.queryByText(/最近检查|最近检测/)).toBeNull();
  expect(dy).toHaveTextContent("抖音号 · sea.77");
  expect(dy).toHaveTextContent("未开启");
  expect(dy).not.toHaveTextContent("已开启");
  expect(dy).not.toHaveTextContent("检查异常");
  expect(dy).not.toHaveTextContent("暂未检查");
  for (const row of [bili, dy]) {
    expect(row.querySelectorAll('svg[viewBox="0 0 36 36"]')).toHaveLength(1);
    expect(row).toHaveTextContent("已保存设置，尚未启用采集");
  }
  server.use(
    http.get(profile, () => HttpResponse.json({ ...creator, live_platform: "bilibili" })),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({
        items: [{ ...account, douyin_handle: "sea.77" }, second],
        next_cursor: null,
      }),
    ),
  );
  expect(bili).not.toHaveTextContent("财经小站");
  for (const row of [bili, dy]) {
    expect(row).toHaveClass("px-3");
    const links = within(row).getAllByRole("link");
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", expect.stringMatching(/^\/creators\/[^/]+#account-/));
  }
  expect(screen.getByText("绑定平台").parentElement).toHaveClass("px-3");
  const user = userEvent.setup();
  await user.type(screen.getByRole("textbox", { name: "搜索博主" }), "sea");
  await user.click(screen.getByRole("button", { name: "已启用" }));
  await user.click(await screen.findByRole("link", { name: "查看B站账号设置" }));
  await waitFor(() => expect(document.getElementById("account-" + second.id)).toHaveFocus());
  expect(screen.getByText("抖音号 · sea.77")).toBeVisible();
  expect(screen.getByText("UID · 12345678")).toBeVisible();
  expect(screen.queryByRole("link", { name: "查看直播监控" })).toBeNull();
  for (const name of ["B站", "抖音"]) {
    const logo = screen.getByRole("img", { name });
    expect(logo).toHaveAttribute("title", name);
    expect(logo.closest("h3")).not.toHaveTextContent(name);
    expect(logo.closest("h3")?.nextElementSibling).toHaveTextContent(
      name === "B站" ? "UID · 12345678" : "抖音号 · sea.77",
    );
  }
  const tip = screen.getByRole("button", { name: "监控设置说明" });
  expect(screen.queryByRole("tooltip")).toBeNull();
  await user.hover(tip);
  expect(screen.getByRole("tooltip")).toHaveTextContent(
    "作品监控和直播监控均可按平台独立开启或关闭。",
  );
  await user.unhover(tip);
  expect(screen.queryByRole("tooltip")).toBeNull();
  await user.click(tip);
  expect(screen.getByRole("tooltip")).toBeVisible();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("tooltip")).toBeNull();
  expect(screen.queryByRole("button", { name: "刷新博主详情" })).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "返回博主管理" })).toBeNull();
  await user.click(screen.getByRole("tab", { name: "博主管理" }));
  const search = await screen.findByRole("textbox", { name: "搜索博主" });
  expect(search).toHaveValue("sea");
  expect(screen.getByRole("button", { name: "已启用" })).toHaveAttribute("aria-pressed", "true");
  await user.click(search);
  await user.keyboard("{Escape}");
  expect(search).toHaveValue("");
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
  const row = await screen.findByRole("group", { name: /抖音/ });
  expect(within(row).getAllByText("未开启")).toHaveLength(2);
  expect(row).toHaveTextContent("UID · 144");
  expect(row).not.toHaveTextContent(account.external_id);
});

it("缺少抖音号时展示并复制数字 UID", async () => {
  const user = userEvent.setup();
  server.use(
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({ items: [account], next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  const card = within(await screen.findByRole("article"));
  expect(card.getByText("UID · 144")).toBeVisible();
  await user.click(card.getByRole("button", { name: "复制UID" }));
  expect(await navigator.clipboard.readText()).toBe("144");
});

it("抖音首次绑定默认关闭两项监控，按账号版本刷新房间不改变设置", async () => {
  let rows: Account[] = [];
  const bound = { ...account, publication_enabled: false };
  let submitted: unknown;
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
      submitted = await request.json();
      rows = [bound];
      return HttpResponse.json(bound);
    }),
    http.post("*/api/v1/accounts/" + account.id + "/room-binding/refresh", ({ request }) => {
      expect(request.headers.get("If-Match")).toBe('"account-revision-3"');
      rows = [{ ...bound, web_rid: "222", room_binding_state: "VERIFIED", revision: 4 }];
      return HttpResponse.json(rows[0]);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  await user.selectOptions(await screen.findByRole("combobox", { name: "平台" }), "douyin");
  const input = screen.getByLabelText("博主主页地址");
  expect(screen.queryByText("平台")).toBeNull();
  expect(screen.queryByText("博主主页地址")).toBeNull();
  const guidance =
    "绑定后自动查找直播间。直播监控和作品监控默认关闭，作品监控仅保存设置，尚未启用采集。";
  expect(input).toHaveAccessibleDescription(guidance);
  await user.type(input, "https://live.douyin.com/222");
  expect(input).toHaveAccessibleDescription(/直播间链接不可用/);
  const submit = screen.getByRole("button", { name: "核验并绑定" });
  expect(submit).toBeDisabled();
  await user.clear(input);
  await user.type(input, account.profile_url);
  await user.click(submit);
  const remaining = within(await screen.findByRole("group", { name: "添加平台账号" }));
  await remaining.findByRole("img", { name: "B站" });
  expect(submitted).toEqual({
    platform: "douyin",
    profile_url: account.profile_url,
    live_enabled: false,
    publication_enabled: false,
  });
  expect(remaining.queryByRole("combobox")).toBeNull();
  expect(remaining.getByText(guidance)).toBeVisible();
  expect(remaining.queryByText("绑定后自动解析直播间。")).toBeNull();
  expect(remaining.getByLabelText("博主主页地址")).toHaveValue("");
  await user.type(remaining.getByLabelText("博主主页地址"), account.profile_url);
  expect(remaining.getByText(/已绑定抖音账号/)).toBeVisible();
  expect(remaining.getByRole("button", { name: "核验并绑定" })).toBeDisabled();
  await user.click(await screen.findByRole("button", { name: "重新解析直播间" }));
  expect(await screen.findByText("222")).toBeVisible();
  expect(screen.getByRole("checkbox", { name: "抖音作品监控" })).not.toBeChecked();
  expect(screen.getByRole("button", { name: "开启直播监控" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
});

it("B站首次绑定不继承抖音的监控，之后可单独保存作品设置", async () => {
  const user = userEvent.setup();
  const existing = { ...account, live_enabled: true };
  const added: Account = {
    ...account,
    id: "00000000-0000-4000-8000-000000000032",
    platform: "bilibili",
    external_id: "123456",
    platform_user_id: null,
    profile_url: "https://space.bilibili.com/123456",
    publication_enabled: false,
  };
  let rows: Account[] = [existing];
  const writes: unknown[] = [];
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: rows, next_cursor: null })),
    http.post(profile + "/accounts", async ({ request }) => {
      writes.push(await request.json());
      rows = [existing, added];
      return HttpResponse.json(added);
    }),
    http.patch("*/api/v1/accounts/:id", async ({ params, request }) => {
      writes.push([params.id, await request.json()]);
      const updated = { ...added, publication_enabled: true, revision: added.revision + 1 };
      rows = [existing, updated];
      return HttpResponse.json(updated);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  await user.click(await screen.findByLabelText("博主主页地址"));
  await user.paste(added.profile_url);
  const submit = screen.getByRole("button", { name: "核验并绑定" });
  await waitFor(() => expect(submit).toBeEnabled());
  await user.click(submit);
  const settings = within(await screen.findByRole("group", { name: "B站监控设置" }));
  const defaults = {
    platform: "bilibili",
    profile_url: added.profile_url,
    live_enabled: false,
    publication_enabled: false,
  };
  expect(writes).toEqual([defaults]);
  const publications = settings.getByRole("checkbox");
  expect(publications).not.toBeChecked();
  await user.click(publications);
  await waitFor(() => expect(publications).toBeChecked());
  expect(publications).toHaveAccessibleDescription("已保存设置，尚未启用采集");
  expect(settings.getByRole("button", { name: "开启直播监控" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  expect(writes).toEqual([defaults, [added.id, { publication_enabled: true }]]);
  const other = within(screen.getByRole("group", { name: "抖音监控设置" }));
  expect(other.getByRole("checkbox")).toBeChecked();
  expect(other.getByRole("button", { name: "关闭直播监控" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

it.each([
  { active: true, accounts: undefined, text: "信息不可用" },
  { active: false, accounts: [], text: "未绑定" },
])(
  "账号列表缺失或档案停用时不开放快捷绑定，档案启用=$active",
  async ({ active, accounts, text }) => {
    server.use(
      http.get(base, () =>
        HttpResponse.json({ items: [{ ...creator, active }], accounts, next_cursor: null }),
      ),
    );
    window.history.replaceState({}, "", "/creators");
    render(<App />);
    const record = within(await screen.findByRole("article", { name: "海风" }));
    expect(record.getByText(text)).toBeVisible();
    expect(record.queryByRole("link", { name: "为海风绑定账号" })).toBeNull();
  },
);

it("从未绑定档案聚焦表单，主页可自动选择平台，不能跳过对应授权", async () => {
  const user = userEvent.setup();
  server.use(
    http.get(base, () => HttpResponse.json({ items: [creator], accounts: [], next_cursor: null })),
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
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  await user.click(await screen.findByRole("link", { name: "为海风绑定账号" }));
  const input = await screen.findByLabelText("博主主页地址");
  await waitFor(() => expect(input).toHaveFocus());
  await user.paste(account.profile_url);
  const platform = screen.getByRole("combobox", { name: "平台" });
  const save = screen.getByRole("button", { name: "核验并绑定" });
  expect(platform).toHaveValue("douyin");
  expect(save).toBeDisabled();
  await user.clear(input);
  await user.paste("https://space.bilibili.com/123");
  expect(platform).toHaveValue("bilibili");
  await waitFor(() => expect(save).toBeEnabled());
});

it("账号的核验异常直接进入对应平台的授权面板，不把监控配置显示为正在录制", async () => {
  const user = userEvent.setup();
  const row = {
    ...account,
    room_binding_state: "UNKNOWN",
    room_error_code: "WAITING_AUTH",
    live_enabled: true,
  };
  server.use(
    http.get(base, () =>
      HttpResponse.json({ items: [creator], accounts: [row], next_cursor: null }),
    ),
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  const link = await screen.findByRole("link", { name: "查看抖音账号设置" });
  expect(link).toHaveAccessibleDescription(/直播间核验需要授权/);
  const article = screen.getByRole("article", { name: "海风" });
  expect(article).toHaveTextContent("已配置");
  expect(article).not.toHaveTextContent(/录制中|已开启/);
  await user.click(link);
  expect(await screen.findByText("已保存设置，尚未启用采集")).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "查看抖音授权" }));
  const dialog = within(await screen.findByRole("dialog", { name: "平台授权" }));
  expect(dialog.getAllByRole("article")[0]).toHaveAttribute(
    "data-testid",
    "platform-credential-douyin",
  );
});

it("已绑定的直播间保留绑定结果，只在授权有问题的账号上提示处理", async () => {
  const other = {
    ...account,
    platform: "bilibili",
    id: "00000000-0000-4000-8000-000000000032",
    external_id: "123",
    room_id: "555",
    room_binding_state: "VERIFIED",
  };
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({
        items: [other, { ...account, room_binding_state: "VERIFIED", web_rid: "222" }],
        next_cursor: null,
      }),
    ),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  expect(await screen.findByText("平台授权已过期")).toBeVisible();
  expect(screen.getAllByText("已绑定")).toHaveLength(2);
  expect(screen.getByRole("button", { name: "查看抖音授权" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "查看B站授权" })).toBeNull();
});

it.each([
  ["LIVE", "直播中"],
  ["OFFLINE", "未开播"],
  ["UNKNOWN", "未知"],
] as const)("长期地址已绑定，不展示历史开播结果 %s", async (status, label) => {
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
  expect(await screen.findByText("222")).toBeVisible();
  expect(screen.queryByText("上次检查时" + label)).toBeNull();
  expect(screen.queryByText(/开播状态|最近检测|最近检查/)).toBeNull();
  expect(document.querySelector("article time")).toBeNull();
  expect(screen.queryByText(/NETWORK_UNKNOWN/)).toBeNull();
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
    http.get(base, ({ request }) => {
      const params = new URL(request.url).searchParams;
      const status = params.get("status");
      const items = [creator, inactive].filter(
        (row) =>
          status !== "expired" &&
          (!params.get("q") || row.id === creator.id) &&
          (status !== "disabled" || !row.active) &&
          (status !== "unbound" || row.id !== creator.id),
      );
      return HttpResponse.json({
        items,
        total_count: items.length,
        accounts: [{ ...account, douyin_handle: "sea.77", platform_nickname: "投资日记" }],
        next_cursor: null,
      });
    }),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  const input = await screen.findByRole("textbox", { name: "搜索博主" });
  await user.type(input, "投资日记");
  expect(screen.getByRole("article", { name: "海风" })).not.toHaveTextContent("投资日记");
  await user.clear(input);
  await user.type(input, "SEA.77");
  expect(await screen.findByRole("link", { name: /海风/ })).toBeVisible();
  await waitFor(() => expect(screen.queryByRole("link", { name: /山林/ })).not.toBeInTheDocument());
  await user.clear(input);
  await user.type(input, "SEC-TEST");
  expect(await screen.findByRole("link", { name: /海风/ })).toBeVisible();
  await waitFor(() => expect(screen.queryByRole("link", { name: /山林/ })).not.toBeInTheDocument());
  await user.click(screen.getByRole("button", { name: "未绑定" }));
  expect(await screen.findByText("没有匹配的博主")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "清除筛选" }));
  expect(input).toHaveValue("");
  await user.click(screen.getByRole("button", { name: "已停用" }));
  expect(await screen.findByRole("link", { name: /山林/ })).toBeVisible();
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
  const edit = await screen.findByRole("button", { name: "编辑博主名称" });
  await user.click(edit);
  const dialog = screen.getByRole("dialog", { name: "修改博主名称" });
  expect(within(dialog).getByRole("button", { name: "保存名称" })).toBeDisabled();
  expect(within(dialog).getByRole("textbox", { name: "博主名称" })).toHaveFocus();
  await user.keyboard("草稿{Escape}");
  expect(screen.queryByRole("dialog", { name: "修改博主名称" })).toBeNull();
  expect(screen.getByRole("heading", { name: "海风" })).toBeVisible();
  expect(edit).toHaveFocus();
  await user.click(edit);
  const reopened = screen.getByRole("dialog", { name: "修改博主名称" });
  expect(within(reopened).getByRole("textbox", { name: "博主名称" })).toHaveValue("海风");
  await user.click(within(reopened).getByRole("button", { name: "取消" }));
  expect(screen.getByRole("button", { name: "停用博主" })).toHaveTextContent(/^停用$/);
  expect(screen.getByRole("button", { name: "删除博主" })).toHaveTextContent(/^删除$/);
  const headerActions = [
    screen.getByRole("button", { name: "停用博主" }),
    screen.getByRole("link", { name: "专用词库" }),
    screen.getByRole("button", { name: "删除博主" }),
  ];
  for (const action of headerActions) {
    expect(action).toHaveClass("h-9", "px-3", "text-sm");
    expect(action).not.toHaveClass("h-8");
  }
  await user.click(screen.getByRole("button", { name: "停用博主" }));
  expect(screen.getByRole("button", { name: "确认停用" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "取消" }));
  expect(writes).toBe(0);
});

it("修改名称失败时保留弹窗草稿，重新读取后按最新版本保存", async () => {
  const user = userEvent.setup();
  let item = creator;
  const revisions: (string | null)[] = [];
  server.use(
    http.get(profile, () => HttpResponse.json(item)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.patch(profile, async ({ request }) => {
      revisions.push(request.headers.get("If-Match"));
      expect(await request.json()).toEqual({ name: "海风观察" });
      if (revisions.length === 1) {
        item = { ...creator, name: "海风财经", revision: 1 };
        return HttpResponse.json({ detail: "档案版本已变更" }, { status: 412 });
      }
      item = { ...item, name: "海风观察", revision: 2 };
      return HttpResponse.json(item);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "编辑博主名称" }));
  const dialog = screen.getByRole("dialog", { name: "修改博主名称" });
  const input = within(dialog).getByRole("textbox", { name: "博主名称" });
  await user.type(input, "观察");
  await user.click(within(dialog).getByRole("button", { name: "保存名称" }));
  expect(await within(dialog).findByRole("alert")).toHaveTextContent("档案版本已变更");
  expect(input).toHaveValue("海风观察");
  await user.click(within(dialog).getByRole("button", { name: "重新加载" }));
  expect(await within(dialog).findByText("当前名称：海风财经")).toBeVisible();
  expect(input).toHaveValue("海风观察");
  await user.click(within(dialog).getByRole("button", { name: "保存名称" }));
  expect(await screen.findByRole("heading", { name: "海风观察" })).toBeVisible();
  expect(revisions).toEqual(['"creator-revision-0"', '"creator-revision-1"']);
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

it.each(["bilibili", "douyin"] as const)("%s 手填保留至自动查询成功，并锁定", async (kind) => {
  const user = userEvent.setup();
  const bili = kind === "bilibili";
  let row: Account = { ...account, platform: kind };
  const link = bili ? "https://live.bilibili.com/" : "https://live.douyin.com/";
  const field = bili ? "room_id" : "web_rid";
  const path = "*/api/v1/accounts/" + row.id;
  let count = 0;
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
    http.patch(path, async ({ request }) => {
      expect(request.headers.get("If-Match")).toBe('"account-revision-3"');
      expect(await request.json()).toEqual({ manual_room_id: "789" });
      row = {
        ...row,
        [field]: "789",
        room_id_source: "MANUAL",
        revision: 4,
        room_binding_revision: 4,
      };
      return HttpResponse.json(row);
    }),
    http.post(path + "/room-binding/refresh", ({ request }) => {
      expect(request.headers.get("If-Match")).toBe(
        '"account-revision-' + String(row.revision) + '"',
      );
      count++;
      row = { ...row, revision: 4 + count, room_binding_revision: 4 + count };
      if (count === 1) row = { ...row, room_error_code: "NETWORK_UNKNOWN" };
      else
        row = {
          ...row,
          [field]: "456",
          room_binding_state: "VERIFIED",
          room_id_source: bili ? "BILIBILI_PROFILE_API" : "DOUYIN_PROFILE",
          room_error_code: null,
        };
      return HttpResponse.json(row);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  const roomName = bili ? "标准直播间" : "长期直播间";
  const empty = within(await screen.findByRole("group", { name: roomName }));
  expect(empty.getByText(roomName)).toBeVisible();
  const pencil = empty.getByRole("button", { name: "手动添加直播间" });
  const refresh = empty.getByRole("button", { name: "重新解析直播间" });
  expect(empty.getByText("未绑定").querySelector("svg")).toBeVisible();
  expect(empty.getByText("未绑定").nextElementSibling).toBe(empty.getByText("—"));
  expect(pencil.nextElementSibling).toBe(refresh);
  expect(pencil.textContent).toBe("");
  expect(refresh.textContent).toBe("");
  await user.click(pencil);
  const input = screen.getByLabelText("直播间号或链接");
  const submit = screen.getByRole("button", { name: "保存直播间" });
  await user.type(input, bili ? "https://live.douyin.com/789" : "https://live.bilibili.com/789");
  expect(submit).toBeDisabled();
  await user.clear(input);
  await user.type(input, link + "789?share=1");
  await user.click(submit);
  expect(await screen.findByText("789")).toBeVisible();
  expect(screen.queryByRole("link", { name: "789" })).toBeNull();
  const pending = screen.getByText("待核验");
  expect(screen.getByText(roomName)).toBeVisible();
  expect(pending).toBeVisible();
  expect(pending.nextElementSibling).toBe(screen.getByText("789"));
  expect(pending.querySelector("svg")).toBeVisible();
  expect(screen.queryByRole("button", { name: "待核验" })).toBeNull();
  const edit = screen.getByRole("button", { name: "修改直播间" });
  expect(edit.nextElementSibling).toBe(screen.getByRole("button", { name: "重新核验直播间" }));
  expect(screen.queryByRole("button", { name: "复制直播间号" })).toBeNull();
  expect(edit.nextElementSibling).toHaveAttribute("title", "重新核验直播间");
  await user.click(edit);
  expect(screen.getByLabelText("直播间号或链接")).toHaveValue("789");
  await user.click(screen.getByRole("button", { name: "取消" }));
  await user.click(screen.getByRole("button", { name: "重新核验直播间" }));
  await screen.findByText(/暂时无法读取.*核验信息/);
  expect(screen.queryByText(/NETWORK_UNKNOWN/)).toBeNull();
  expect(screen.getByText("789")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "重新核验直播间" }));
  expect(await screen.findByText("456")).toBeVisible();
  expect(screen.queryByText(/待核验|核验中/)).toBeNull();
  const verified = screen.getByText("已绑定");
  expect(screen.getByText(roomName)).toBeVisible();
  expect(verified).toBeVisible();
  expect(verified.querySelector("svg")).toBeVisible();
  expect(screen.queryByRole("button", { name: "已绑定" })).toBeNull();
  expect(screen.getByRole("button", { name: "复制直播间号" })).toBeEnabled();
  expect(
    screen.queryByRole("button", { name: /核验直播间|修改直播间|手动添加直播间|重新解析直播间/ }),
  ).toBeNull();
});

it("抖音卡片仅保留公开抖音号和房间号复制，不展示头像、昵称、UID 或外链", async () => {
  const user = userEvent.setup();
  const row: Account = {
    ...account,
    platform_nickname: "旧昵称",
    douyin_handle: "sea.77",
    web_rid: "333",
    room_binding_state: "VERIFIED",
  };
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
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  const card = within(await screen.findByRole("article"));
  expect(card.queryByRole("link")).toBeNull();
  const glossary = screen.getByRole("link", { name: "专用词库" });
  expect(glossary.closest("header")).not.toBeNull();
  expect(glossary).toHaveAttribute("href", `/glossary/${creator.id}`);
  expect(card.queryByText(/旧昵称|UID|sec-test|刷新平台资料|更多账号信息/)).toBeNull();
  expect(document.querySelector("article img")).toBeNull();
  expect(card.getByText("333")).toBeVisible();
  await user.click(card.getByRole("button", { name: "复制抖音号" }));
  expect(await navigator.clipboard.readText()).toBe("sea.77");
  await user.click(card.getByRole("button", { name: "复制直播间号" }));
  expect(await navigator.clipboard.readText()).toBe("333");
});

it("删除前可取消，解绑后保留档案，归档博主后回到列表", async () => {
  const user = userEvent.setup();
  let items = [account];
  let deleted = false;
  let archiveAttempts = 0;
  server.use(
    http.get(base, () => HttpResponse.json({ items: [], accounts: [], next_cursor: null })),
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items, next_cursor: null })),
    http.delete("*/api/v1/accounts/" + account.id, ({ request }) => {
      expect(request.headers.get("If-Match")).toBe('"account-revision-3"');
      expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
      items = [];
      return new HttpResponse(null, { status: 204 });
    }),
    http.delete(profile, ({ request }) => {
      expect(request.headers.get("If-Match")).toBe('"creator-revision-0"');
      archiveAttempts++;
      if (archiveAttempts === 1) return new HttpResponse(null, { status: 503 });
      deleted = true;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  const detailPath = "/creators/" + creator.id;
  const hasDetailTab = () =>
    useLayoutStore.getState().tabs.some((tab) => tabIdentity(tab.path) === detailPath);
  window.history.replaceState({}, "", detailPath);
  render(<App />);
  const click = async (name: string) => user.click(await screen.findByRole("button", { name }));
  await click("删除抖音账号");
  await click("取消");
  expect(items).toHaveLength(1);
  await click("删除抖音账号");
  await click("确认删除");
  expect(await screen.findByText("尚未绑定平台账号")).toBeVisible();
  expect(deleted).toBe(false);
  expect(hasDetailTab()).toBe(true);
  await click("删除博主");
  await click("确认删除");
  expect(await within(screen.getByRole("dialog")).findByRole("alert")).toBeVisible();
  expect(hasDetailTab()).toBe(true);
  await click("确认删除");
  await waitFor(() => expect(window.location.pathname).toBe("/creators"));
  expect(deleted).toBe(true);
  expect(hasDetailTab()).toBe(false);
});

it("换绑校验平台与原主页，失败保留输入，重试使用同一幂等键", async () => {
  const user = userEvent.setup();
  const keys: (string | null)[] = [];
  let row = account;
  const url = "https://www.douyin.com/user/sec-other";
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
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
    http.post(profile + "/accounts/" + account.id + "/replace", async ({ request }) => {
      expect(request.headers.get("If-Match")).toBe('"account-revision-3"');
      expect(await request.json()).toEqual({ platform: "douyin", profile_url: url });
      keys.push(request.headers.get("Idempotency-Key"));
      if (keys.length === 1) return HttpResponse.error();
      row = {
        ...account,
        id: creator.id,
        profile_url: url,
        douyin_handle: "new77",
        publication_enabled: false,
      };
      return HttpResponse.json(row);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  const edit = await screen.findByRole("button", { name: "更换抖音账号" });
  await waitFor(() => expect(edit).toBeEnabled());
  await user.click(edit);
  const input = await screen.findByRole("textbox", { name: /新抖音主页/ });
  const save = screen.getByRole("button", { name: "核验并更换" });
  for (const value of ["https://space.bilibili.com/123", account.profile_url]) {
    fireEvent.change(input, { target: { value } });
    expect(save).toBeDisabled();
  }
  fireEvent.change(input, { target: { value: url } });
  await user.click(save);
  await screen.findByRole("alert");
  expect(input).toHaveValue(url);
  await user.click(save);
  expect(await screen.findByText(/new77/)).toBeVisible();
  expect(keys[0]).toBeTruthy();
  expect(keys).toEqual([keys[0], keys[0]]);
});

it.each([
  ["NETWORK_UNKNOWN", "暂时无法读取B站核验信息，请稍后重试。"],
  ["ROOM_UNKNOWN", "未获取到可核验的直播间号，可点击铅笔手动填写。"],
  ["WAITING_AUTH", "请先检查B站授权，再核验直播间。"],
])("B站直播间核验提示区分 %s", async (code, message) => {
  const row: Account = {
    ...account,
    platform: "bilibili",
    external_id: "123",
    profile_url: "https://space.bilibili.com/123",
    platform_user_id: null,
    room_binding_state: "UNKNOWN",
    room_error_code: code,
  };
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth" }],
      }),
    ),
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  expect(await screen.findByText(message)).toBeVisible();
  if (code === "ROOM_UNKNOWN")
    expect(screen.getByRole("button", { name: "手动添加直播间" })).toBeEnabled();
  expect(screen.queryByText(new RegExp(code))).toBeNull();
  expect(screen.queryByText("未开播")).toBeNull();
});

it("未开播时直接关闭监控，不等待封存或提示下播后操作", async () => {
  const user = userEvent.setup();
  const calls: string[] = [];
  const row = {
    ...account,
    live_enabled: true,
    live_status: "OFFLINE",
    recording_session_id: null,
  };
  server.use(
    http.get(profile, () => HttpResponse.json({ ...creator, live_platform: "douyin" })),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
    http.put("*/api/v1/live-sessions/:id/recording-stop", () => {
      calls.push("stop");
      return HttpResponse.json({ state: "STOPPING" });
    }),
    http.patch("*/api/v1/accounts/" + row.id, async ({ request }) => {
      expect(await request.json()).toEqual({ live_enabled: false });
      calls.push("disable");
      return HttpResponse.json({ ...row, live_enabled: false });
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "关闭直播监控" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  await waitFor(() => expect(calls).toEqual(["disable"]));
});

it.each(["STOPPED", "FAILED"])(
  "关闭监控先确认停录，按封存结果 %s 决定是否写配置",
  async (state) => {
    const user = userEvent.setup();
    const calls: string[] = [];
    const row = {
      ...account,
      live_enabled: true,
      recording_session_id: "00000000-0000-4000-8000-000000000088",
    };
    server.use(
      http.get(profile, () => HttpResponse.json({ ...creator, live_platform: "douyin" })),
      http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
      http.put(
        "*/api/v1/live-sessions/" + row.recording_session_id + "/recording-stop",
        ({ request }) => {
          expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
          calls.push("stop");
          return HttpResponse.json({ state });
        },
      ),
      http.patch("*/api/v1/accounts/" + row.id, async ({ request }) => {
        calls.push("switch");
        expect(await request.json()).toEqual({ live_enabled: false });
        return HttpResponse.json({ ...row, live_enabled: false });
      }),
    );
    window.history.replaceState({}, "", "/creators/" + creator.id);
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "关闭直播监控" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("海风 · 抖音账号");
    await user.click(screen.getByRole("button", { name: "取消" }));
    expect(calls).toEqual([]);
    await user.click(screen.getByRole("button", { name: "关闭直播监控" }));
    await user.click(screen.getByRole("button", { name: "停止录制并关闭" }));
    if (state === "FAILED") {
      expect(await screen.findByRole("alert")).toHaveTextContent("未确认录像封存成功");
      expect(calls).toEqual(["stop"]);
    } else {
      await waitFor(() => expect(calls).toEqual(["stop", "switch"]));
    }
  },
);

it.each([false, true])("双平台停用逐场核验，只补未封存项（首次部分失败 %s）", async (partial) => {
  const user = userEvent.setup();
  const biliId = "12345678-0000-4000-8000-000000000001";
  const dyId = "12345678-0000-4000-8000-000000000002";
  const stopped: string[] = [];
  let item = { ...creator, active_session_id: biliId, live_platform: "bilibili" as const };
  const bili: Account = {
    ...account,
    id: "12345678-0000-4000-8000-000000000003",
    platform: "bilibili",
    live_enabled: true,
    active_session_id: biliId,
    recording_session_id: biliId,
  };
  const dy: Account = {
    ...account,
    live_enabled: true,
    active_session_id: dyId,
    recording_session_id: dyId,
  };
  server.use(
    http.get(profile, () => HttpResponse.json(item)),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({ items: [bili, dy], next_cursor: null }),
    ),
    http.put("*/api/v1/live-sessions/:id/recording-stop", ({ params }) => {
      stopped.push(String(params.id));
      if (partial && params.id === dyId && stopped.filter((id) => id === dyId).length === 1)
        return HttpResponse.error();
      return HttpResponse.json({ state: "STOPPED" });
    }),
    http.get("*/api/v1/live-sessions/:id/recording-stop", () =>
      HttpResponse.json({ state: "ACTIVE" }),
    ),
    http.patch(profile, async ({ request }) => {
      expect(await request.json()).toEqual({ active: false });
      expect(new Set(stopped)).toEqual(new Set([biliId, dyId]));
      item = { ...item, active: false };
      return HttpResponse.json(item);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "停用博主" }));
  expect(screen.getByRole("button", { name: "全部场次结束后停用" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "停止录制并停用" }));
  if (partial) {
    expect(await screen.findByText(/抖音 .*待确认/)).toBeVisible();
    expect(screen.getByText(/B站 .*已封存/)).toBeVisible();
    expect(item.active).toBe(true);
    await user.click(screen.getByRole("button", { name: "核对封存结果" }));
    await screen.findByText(/抖音 .*仍在录制/);
    await user.click(screen.getByRole("button", { name: "停用博主" }));
    await user.click(screen.getByRole("button", { name: "停止录制并停用" }));
  }
  expect(await screen.findByRole("button", { name: "启用博主" })).toBeVisible();
  expect(stopped.filter((id) => id === biliId)).toHaveLength(1);
  expect(stopped).toHaveLength(partial ? 3 : 2);
});

it.each([
  ["关闭直播监控", "本场结束后关闭", "disable", "关闭直播监控"],
  ["停用博主", "本场结束后停用", "deactivate", "停用博主"],
])("从%s安排本场结束后执行，重开页面可撤销", async (trigger, label, action, description) => {
  const user = userEvent.setup();
  const sid = "12345678-0000-4000-8000-000000000001";
  const target = { ...account, id: "12345678-0000-4000-8000-000000000002", platform: "bilibili" };
  let item: Creator = { ...creator, active_session_id: sid, live_platform: "douyin" };
  const calls: string[] = [];
  server.use(
    http.get(profile, () => HttpResponse.json(item)),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({
        items: [
          { ...account, live_enabled: true, active_session_id: sid, recording_session_id: sid },
          target,
        ],
        next_cursor: null,
      }),
    ),
    http.put(profile + "/after-live", async ({ request }) => {
      expect(request.headers.get("If-Match")).toBe(
        '"creator-revision-' + String(item.revision) + '"',
      );
      expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
      const body = (await request.json()) as NonNullable<Creator["after_live"]>;
      expect(body.session_id).toBe(sid);
      if (body.action === "switch") expect(body.target_id).toBe(target.id);
      calls.push(body.action);
      item = {
        ...item,
        revision: item.revision + 1,
        after_live: body.action === "cancel" ? null : body,
      };
      return HttpResponse.json(item);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  const page = render(<App />);
  await user.click(await screen.findByRole("button", { name: trigger }));
  await user.click(screen.getByRole("button", { name: label }));
  expect(await screen.findByRole("region", { name: "待执行操作" })).toHaveTextContent(description);
  page.unmount();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "撤销安排" }));
  await waitFor(() => expect(screen.queryByRole("region", { name: "待执行操作" })).toBeNull());
  expect(calls).toEqual([action, "cancel"]);
  expect(screen.getByRole("button", { name: "关闭直播监控" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

it.each([["关闭直播监控", "本场结束后关闭", "disable"]])(
  "下播确认期间%s只能安排自然关场后执行",
  async (trigger, label, action) => {
    const user = userEvent.setup();
    const sid = "12345678-0000-4000-8000-000000000001";
    const target = { ...account, id: "12345678-0000-4000-8000-000000000002", platform: "bilibili" };
    let item: Creator = {
      ...creator,
      active_session_id: sid,
      closing_session_id: sid,
      live_platform: "douyin",
    };
    const calls: string[] = [];
    server.use(
      http.get(profile, () => HttpResponse.json(item)),
      http.get(profile + "/accounts", () =>
        HttpResponse.json({
          items: [
            { ...account, live_enabled: true, active_session_id: sid, closing_session_id: sid },
            target,
          ],
          next_cursor: null,
        }),
      ),
      http.patch(profile + "/live-platform", () => {
        calls.push("immediate");
        return HttpResponse.error();
      }),
      http.put(profile + "/after-live", async ({ request }) => {
        const body = (await request.json()) as NonNullable<Creator["after_live"]>;
        expect(body.session_id).toBe(sid);
        expect(body.action).toBe(action);
        calls.push(action);
        item = { ...item, revision: item.revision + 1, after_live: body };
        return HttpResponse.json(item);
      }),
    );
    window.history.replaceState({}, "", "/creators/" + creator.id);
    render(<App />);
    await user.click(await screen.findByRole("button", { name: trigger }));
    expect(screen.getByRole("dialog")).toHaveTextContent("等待下播确认或封存");
    expect(screen.queryByRole("button", { name: /立即切换|立即关闭|停止录制并/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: label }));
    expect(await screen.findByRole("region", { name: "待执行操作" })).toBeVisible();
    expect(calls).toEqual([action]);
  },
);

it.each(["关闭直播监控", "停用博主"])(
  "独立测试保留的批量%s组件，跳过录制并独立报告失败",
  async (label) => {
    const user = userEvent.setup();
    const items: Creator[] = ["甲", "乙", "丙"].map((name, i) => ({
      ...creator,
      name,
      id: creator.id.slice(0, -1) + String(i),
      live_platform: "douyin",
      revision: i,
    }));
    const accounts = items.map((row, i) => ({
      ...account,
      id: account.id.slice(0, -1) + String(i),
      creator_id: row.id,
      live_enabled: true,
      recording_session_id: i === 2 ? creator.id : null,
    }));
    const calls: string[] = [];
    const suffix = label === "停用博主" ? "" : "/live-platform";
    server.use(
      http.patch(base + "/:id" + suffix, async ({ params, request }) => {
        const row = items.find((r) => r.id === params.id);
        if (!row) throw new Error("未选中该博主");
        calls.push(row.name);
        expect(request.headers.get("If-Match")).toBe(
          '"creator-revision-' + String(row.revision) + '"',
        );
        expect(await request.json()).toEqual(suffix ? { account_id: null } : { active: false });
        return row.name === "甲" ? HttpResponse.error() : HttpResponse.json(row);
      }),
    );
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <SessionProvider>
            <BatchManagement
              items={items.map((row) => ({
                row,
                accounts: accounts.filter((item) => item.creator_id === row.id),
              }))}
            />
          </SessionProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await user.click(await screen.findByRole("button", { name: "批量管理" }));
    await user.click(screen.getByRole("button", { name: label }));
    expect(screen.getByRole("checkbox", { name: "选择丙" })).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /全选可操作/ }));
    await user.click(screen.getByRole("button", { name: "下一步（2）" }));
    expect(calls).toEqual([]);
    await user.click(screen.getByRole("button", { name: "确认" + label + "（2）" }));
    expect(await screen.findByText("成功 1 项，未完成 1 项。")).toBeVisible();
    expect(calls).toEqual(["甲", "乙"]);
  },
);

it("未执行提醒跳转详情并按北京时间显示本场结束后的安排", async () => {
  const user = userEvent.setup();
  const entry = {
    id: account.id,
    session_id: creator.id,
    action: "switch",
    status: "expired",
    reason: "target_unavailable",
    at: "2026-12-18T03:20:21Z",
    target_id: account.id,
    platform: "douyin",
  };
  const item = { ...creator, after_live_history: [entry] };
  server.use(
    http.get(base, () => HttpResponse.json({ items: [item], accounts: [], next_cursor: null })),
    http.get(profile, () => HttpResponse.json(item)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  expect(await screen.findByRole("alert")).toHaveTextContent("本场结束后的安排未执行，请查看原因");
  await user.click(within(screen.getByRole("alert")).getByRole("link", { name: creator.name }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "本场结束后切换直播平台 · 抖音未执行。目标账号已失效",
  );
  const history = within(await screen.findByRole("region", { name: "本场结束后的安排" }));
  expect(history.getByText("2026/12/18 11:20:21")).not.toBeVisible();
  await user.click(history.getByText("本场结束后的安排"));
  expect(history.getByText("2026/12/18 11:20:21")).toBeVisible();
  expect(history.getByText("本场结束后切换直播平台 · 抖音")).toBeVisible();
});

it("同一次本场结束后关闭监控合并显示安排和执行", async () => {
  const user = userEvent.setup();
  const session = "12345678-0000-4000-8000-000000000001";
  const item = {
    ...creator,
    after_live_history: [
      {
        id: "12345678-0000-4000-8000-000000000011",
        session_id: session,
        action: "disable",
        status: "applied",
        reason: null,
        at: "2026-12-21T14:14:53Z",
        target_id: null,
        platform: "douyin",
      },
      {
        id: "12345678-0000-4000-8000-000000000012",
        session_id: session,
        action: "disable",
        status: "scheduled",
        reason: null,
        at: "2026-12-21T14:14:02Z",
        target_id: null,
        platform: "douyin",
      },
    ],
  };
  server.use(
    http.get(profile, () => HttpResponse.json(item)),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({ items: [{ ...account, live_enabled: false }], next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  expect(await screen.findByRole("heading", { name: "平台账号" })).toBeVisible();
  const history = within(await screen.findByRole("region", { name: "本场结束后的安排" }));
  expect(history.getByText("本场结束后的安排")).toBeVisible();
  expect(history.getByText("最近 1 次")).toBeVisible();
  expect(screen.queryByText("下播操作记录")).toBeNull();
  await user.click(history.getByText("本场结束后的安排"));
  expect(history.getByText("本场结束后关闭直播监控 · 抖音")).toBeVisible();
  expect(history.getAllByText("已执行").length).toBeGreaterThan(0);
  expect(history.getByText("已安排")).toBeVisible();
  expect(history.getByText("2026/12/21 22:14:02")).toBeVisible();
  expect(history.getByText("2026/12/21 22:14:53")).toBeVisible();
  const accounts = screen.getByRole("region", { name: "平台账号" });
  expect(
    accounts.compareDocumentPosition(screen.getByRole("region", { name: "本场结束后的安排" })) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

it("录制阻止归档和本账号解绑，不影响另一平台，点按仅重新检查", async () => {
  const user = userEvent.setup();
  let recording = true;
  let writes = 0;
  const reason = "请先在直播详情停止录制，等待封存完成后再删除。";
  const other = { ...account, id: account.id + "2", platform: "bilibili", external_id: "123" };
  server.use(
    http.get(profile, () =>
      HttpResponse.json({ ...creator, delete_blocker: recording ? reason : null }),
    ),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({
        items: [
          {
            ...account,
            recording_session_id: recording ? creator.id : null,
            delete_blocker: recording ? reason : null,
          },
          other,
        ],
        next_cursor: null,
      }),
    ),
    http.put("*/api/v1/live-sessions/:id/recording-stop", () => {
      writes++;
      return HttpResponse.json({ state: "STOPPED" });
    }),
    http.delete("*/api/v1/accounts/:id", () => {
      writes++;
      return new HttpResponse(null, { status: 204 });
    }),
    http.delete(profile, () => {
      writes++;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  const button = (name: string) => screen.getByRole("button", { name });
  await screen.findByRole("button", { name: "删除B站账号" });
  const cards = screen.getAllByRole("article");
  expect(cards).toHaveLength(2);
  for (const card of cards) {
    expect(within(card).queryByText("专用词库")).toBeNull();
  }
  expect(screen.getByRole("link", { name: "专用词库" })).toHaveAttribute(
    "href",
    `/glossary/${creator.id}`,
  );
  await screen.findByRole("button", { name: "删除博主" });
  for (const name of ["删除博主", "删除抖音账号"]) {
    expect(button(name)).toHaveAttribute("aria-disabled", "true");
    await user.click(button(name));
    expect(screen.getByRole("tooltip")).toHaveTextContent(reason);
    expect(screen.queryByRole("dialog")).toBeNull();
    await user.keyboard("{Escape}");
  }
  await user.click(button("删除B站账号"));
  expect(button("确认删除")).toBeEnabled();
  await user.click(button("取消"));
  recording = false;
  await user.click(button("删除抖音账号"));
  await waitFor(() => expect(button("删除博主")).not.toHaveAttribute("aria-disabled"));
  expect(writes).toBe(0);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("解绑确认时新增未结费用，自动刷新并阻止重复删除", async () => {
  const user = userEvent.setup();
  let writes = 0;
  const reason = "关联任务费用尚未结清，请等待预留释放或完成对账。";
  server.use(
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({
        items: [{ ...account, delete_blocker: writes ? reason : null }],
        next_cursor: null,
      }),
    ),
    http.delete("*/api/v1/accounts/" + account.id, () => {
      writes++;
      return HttpResponse.json({ status: 409, detail: reason }, { status: 409 });
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "删除抖音账号" }));
  const confirm = screen.getByRole("button", { name: "确认删除" });
  await user.click(confirm);
  await waitFor(() =>
    expect(within(screen.getByRole("dialog")).getByRole("alert")).toHaveTextContent("费用"),
  );
  expect(confirm).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "取消" }));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "删除抖音账号" })).toHaveAttribute(
      "aria-disabled",
      "true",
    ),
  );
  expect(writes).toBe(1);
});

it("在播换绑先预核验，核验失败和取消都不会停录，确认只提交对应场次", async () => {
  const user = userEvent.setup();
  const session_id = "12345678-0000-4000-8000-000000000003";
  const row = { ...account, recording_session_id: session_id, active_session_id: session_id };
  const path = profile + "/accounts/" + account.id + "/replace";
  const preview = {
    session_id,
    run_id: "12345678-0000-4000-8000-000000000006",
    external_id: "sec-other",
    uid: "999",
    nickname: "蓝天",
  };
  const calls: string[] = [];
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
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [row], next_cursor: null })),
    http.put("*/api/v1/live-sessions/:id/recording-stop", () => {
      calls.push("stop");
      return HttpResponse.error();
    }),
    http.post(path + "/preview", async ({ request }) => {
      expect(await request.json()).toMatchObject({ session_id });
      calls.push("check");
      return calls.length === 1 ? HttpResponse.error() : HttpResponse.json(preview);
    }),
    http.post(path, async ({ request }) => {
      expect(await request.json()).toMatchObject({ confirm_stop: preview });
      calls.push("commit");
      return HttpResponse.json(account);
    }),
  );
  window.history.replaceState({}, "", "/creators/" + creator.id);
  render(<App />);
  for (let i = 0; i < 2; i++) {
    const edit = await screen.findByRole("button", { name: "更换抖音账号" });
    await waitFor(() => expect(edit).toBeEnabled());
    await user.click(edit);
    fireEvent.change(await screen.findByRole("textbox", { name: /新抖音主页/ }), {
      target: { value: "https://www.douyin.com/user/sec-other" },
    });
    const check = screen.getByRole("button", { name: "核验新账号" });
    await user.click(check);
    if (i === 0) {
      await screen.findByText(/无法安全核验/);
      await user.click(check);
    }
    await screen.findByText(/蓝天/);
    expect(calls.every((c) => c === "check")).toBe(true);
    await user.click(screen.getByRole("button", { name: i === 0 ? "取消" : "停录并换绑" }));
  }
  await waitFor(() => expect(calls).toEqual(["check", "check", "check", "commit"]));
});

it("主页先核对身份与归属，换链接清空确认，保存意愿后幂等提交", async () => {
  const user = userEvent.setup();
  const keys: (string | null)[] = [];
  const requests: unknown[] = [];
  let previews = 0;
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get(base, () => HttpResponse.json({ items: [], accounts: [], next_cursor: null })),
    http.get(profile, () => HttpResponse.json(creator)),
    http.get(profile + "/accounts", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.post(base + "/from-profile/preview", async ({ request }) => {
      expect(request.headers.get("X-CSRF-Token")).toBe(sessionFixture.csrf_token);
      const body = await request.json();
      previews++;
      const id = previews === 1 ? "123" : "456";
      expect(body).toEqual({
        platform: "bilibili",
        profile_url: "https://space.bilibili.com/" + id,
      });
      return HttpResponse.json({
        nickname: "海风",
        uid: id,
        external_id: id,
        owner_name: previews === 1 ? "海风" : null,
        owner_id: previews === 1 ? creator.id : null,
      });
    }),
    http.post(base + "/from-profile", async ({ request }) => {
      keys.push(request.headers.get("Idempotency-Key"));
      requests.push(await request.json());
      return keys.length === 1
        ? HttpResponse.error()
        : HttpResponse.json({ ...account, platform: "bilibili", external_id: "456" });
    }),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "添加博主" }));
  const url = screen.getByRole("textbox", { name: "博主主页" });
  const input = (id: string) =>
    fireEvent.change(url, { target: { value: "https://space.bilibili.com/" + id } });
  input("123");
  const identify = screen.getByRole("button", { name: "识别主页" });
  await waitFor(() => expect(identify).toBeEnabled());
  await user.click(identify);
  expect(await screen.findByRole("link", { name: /已绑定，查看博主/ })).toHaveAttribute(
    "href",
    "/creators/" + creator.id,
  );
  expect(screen.queryByRole("button", { name: "确认添加" })).toBeNull();
  input("456");
  await user.click(screen.getByRole("button", { name: "识别主页" }));
  expect(await screen.findByRole("textbox", { name: "博主名称" })).toHaveValue("海风");
  const live = screen.getByRole("checkbox", { name: "直播监控" });
  expect(live).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: /作品监控/ })).not.toBeChecked();
  await user.click(live);
  expect(keys).toHaveLength(0);
  const submit = screen.getByRole("button", { name: "确认添加" });
  await user.click(submit);
  await waitFor(() => expect(submit).toBeEnabled());
  await user.click(submit);
  await waitFor(() => expect(window.location.pathname).toBe("/creators/" + creator.id));
  expect(requests[0]).toEqual({
    platform: "bilibili",
    profile_url: "https://space.bilibili.com/456",
    uid: "456",
    external_id: "456",
    name: "海风",
    live_enabled: true,
    publication_enabled: false,
  });
  expect(keys[0]).toBeTruthy();
  expect(keys).toEqual([keys[0], keys[0]]);
  expect(previews).toBe(2);
});

it("添加时授权过期，打开对应身份，关闭后恢复主页且不自动提交", async () => {
  const user = userEvent.setup();
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
    http.get(base, () => HttpResponse.json({ items: [], accounts: [], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "添加博主" }));
  const url = "https://www.douyin.com/user/example";
  fireEvent.change(screen.getByRole("textbox", { name: "博主主页" }), { target: { value: url } });
  await user.click(await screen.findByRole("button", { name: "查看抖音授权" }));
  expect(await screen.findByRole("dialog", { name: "平台授权" })).toBeVisible();
  await user.keyboard("{Escape}");
  expect(await screen.findByRole("textbox", { name: "博主主页" })).toHaveValue(url);
  expect(screen.getByRole("button", { name: "识别主页" })).toBeDisabled();
});
