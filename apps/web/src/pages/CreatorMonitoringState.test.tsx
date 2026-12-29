import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";

import { App } from "../App";
import type { Account, Creator } from "../api/creators";
import { credentialPageFixture, healthFixture } from "../test/fixtures";
import { BrowserEventSource } from "../test/setup";
import { server } from "../test/server";

const creator: Creator = {
  id: "00000000-0000-4000-8000-000000000061",
  name: "海桐",
  active: true,
  created_at: "2026-12-15T00:00:00Z",
  revision: 3,
  live_platform: null,
  delete_blocker: null,
};
const bili: Account = {
  id: "00000000-0000-4000-8000-000000000062",
  creator_id: creator.id,
  platform: "bilibili",
  external_id: "123456",
  platform_user_id: null,
  profile_url: "https://space.bilibili.com/123456",
  revision: 7,
  room_id: "4567",
  web_rid: null,
  room_binding_revision: 2,
  room_binding_state: "VERIFIED",
  room_id_source: "BILIBILI_PROFILE_API",
  room_checked_at: "2026-12-17T00:05:10Z",
  room_error_code: null,
  live_status: "OFFLINE",
  live_enabled: true,
  publication_enabled: true,
  delete_blocker: null,
};
const douyin: Account = {
  ...bili,
  id: "00000000-0000-4000-8000-000000000063",
  platform: "douyin",
  external_id: "sec-example",
  platform_user_id: "333",
  profile_url: "https://www.douyin.com/user/sec-example",
  revision: 4,
  room_id: null,
  web_rid: "8765",
  room_id_source: "DOUYIN_PROFILE",
};
const base = "*/api/v1/creators";
const profile = base + "/" + creator.id;

function mockPlatformAuth() {
  // B站授权可用，抖音授权已过期。两个账号的房间及监控配置独立保留。
  server.use(
    http.get("*/api/v1/health", () =>
      HttpResponse.json({
        ...healthFixture,
        components: [{ name: "runtime", status: "mode:auth,capture:off,paid:off,remote:off" }],
      }),
    ),
    http.get("*/api/v1/credentials", () => HttpResponse.json(credentialPageFixture)),
  );
}

function openDirectory(data: { creator: Creator; accounts: Account[] }) {
  server.use(
    http.get(base, () =>
      HttpResponse.json({ items: [data.creator], accounts: data.accounts, next_cursor: null }),
    ),
    http.get(profile, () => HttpResponse.json(data.creator)),
    http.get(profile + "/accounts", () =>
      HttpResponse.json({ items: data.accounts, next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/creators");
  render(<App />);
}

it("列表和档案只在监控确认的对应平台标记直播中，录制和绑定检查均不代替开播", async () => {
  const user = userEvent.setup();
  const status = {
    account_id: douyin.id,
    creator_id: creator.id,
    platform: "douyin",
    state: "LIVE",
    reason: null,
  };
  server.use(http.get("*/api/v1/live-monitors", () => HttpResponse.json({ items: [status] })));
  openDirectory({
    creator,
    accounts: [{ ...bili, live_status: "LIVE", recording_session_id: "old" }, douyin],
  });
  const row = await screen.findByRole("group", { name: "抖音账号" });
  expect(await within(row).findByText("直播中")).toBeVisible();
  expect(row).toHaveTextContent("已开启");
  const other = screen.getByRole("group", { name: "B站账号" });
  expect(other).toHaveTextContent("录制进行中");
  expect(other).not.toHaveTextContent("直播中");
  await user.click(within(row).getByRole("link"));
  const panel = await screen.findByRole("group", { name: "抖音监控设置" });
  expect(await screen.findByText("直播中")).toBeVisible();
  expect(panel.closest("article")).toHaveTextContent("直播中");
  expect(
    screen.getByRole("group", { name: "B站监控设置" }).closest("article"),
  ).not.toHaveTextContent("直播中");
});

it("监控刷新失败撤下在播标记，保留账号设置", async () => {
  let failed = false;
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      failed
        ? new HttpResponse(null, { status: 503 })
        : HttpResponse.json({
            items: [
              {
                account_id: bili.id,
                creator_id: creator.id,
                platform: "bilibili",
                state: "LIVE",
                reason: null,
              },
            ],
          }),
    ),
  );
  openDirectory({ creator, accounts: [bili] });
  const badge = await screen.findByText("直播中");
  failed = true;
  const events = BrowserEventSource.instances.at(-1);
  if (!events) throw Error("没有事件连接");
  act(() => {
    events.dispatchEvent(
      new MessageEvent("stream.reset", { data: JSON.stringify({ reason: "cursor_expired" }) }),
    );
  });
  await waitFor(() => expect(badge).not.toBeInTheDocument());
  expect(screen.getByRole("group", { name: "B站账号" })).toHaveTextContent("直播监控已开启");
});

it.each([
  { state: "UNKNOWN", reason: "STALE" },
  { platform: "bilibili" },
  { creator_id: "other" },
  { state: "OFFLINE" },
])("监控不匹配或未确认时隐藏在播标记 %o", async (patch) => {
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          {
            account_id: douyin.id,
            creator_id: creator.id,
            platform: "douyin",
            state: "LIVE",
            reason: null,
            ...patch,
          },
          {
            account_id: bili.id,
            creator_id: creator.id,
            platform: "bilibili",
            state: "LIVE",
            reason: null,
          },
        ],
      }),
    ),
  );
  openDirectory({ creator, accounts: [bili, { ...douyin, live_status: "LIVE" }] });
  await screen.findByText("直播中");
  expect(screen.getByRole("group", { name: "抖音账号" })).not.toHaveTextContent("直播中");
});

it.each([
  ["UNRESOLVED", null, "直播间待绑定"],
  ["RESOLVING", null, null],
  ["UNKNOWN", "NETWORK_UNKNOWN", "直播间核验未完成"],
  ["INVALID", null, "请核对直播间号"],
  ["CONFLICT", "TARGET_MISMATCH", "请核对直播间归属"],
] as const)("房间为 %s 时仅显示已配置，不借用另一平台的核验结果", async (state, error, issue) => {
  openDirectory({
    creator,
    accounts: [
      bili,
      {
        ...douyin,
        room_binding_state: state,
        web_rid: null,
        room_id_source: null,
        room_error_code: error,
        live_status: "UNKNOWN",
      },
    ],
  });
  const article = within(await screen.findByRole("article", { name: creator.name }));
  const verified = article.getByRole("group", { name: "B站账号" });
  const pending = article.getByRole("group", { name: "抖音账号" });
  expect(verified).toHaveTextContent("直播监控已开启");
  expect(pending).toHaveTextContent("直播监控已配置");
  expect(pending).not.toHaveTextContent("已开启");
  if (issue) {
    expect(within(pending).getByRole("link")).toHaveAccessibleDescription(new RegExp(issue));
    expect(verified).not.toHaveTextContent(issue);
  }
  for (const row of [verified, pending]) {
    expect(row).toHaveTextContent("作品监控已保存设置，尚未启用采集");
    expect(row).not.toHaveTextContent(/正在监听|直播中|录制中/);
  }
});

it("停用档案仅保留配置，历史在播状态不能开启已关闭的账号", async () => {
  openDirectory({
    creator: { ...creator, active: false },
    accounts: [bili, { ...douyin, live_enabled: false, live_status: "LIVE" }],
  });
  const article = await screen.findByRole("article", { name: creator.name });
  expect(article).toHaveTextContent("已停用");
  expect(within(article).getByRole("group", { name: "B站账号" })).toHaveTextContent(
    "直播监控已配置",
  );
  expect(within(article).getByRole("group", { name: "抖音账号" })).toHaveTextContent(
    "直播监控未开启",
  );
  expect(article).not.toHaveTextContent(/已开启|正在监听|直播中|录制中/);
});

it("换绑按平台核验，冲突保留原绑定，成功后只重置新账号的监控", async () => {
  const user = userEvent.setup();
  const data = { creator, accounts: [bili, douyin] };
  const replacement: Account = {
    ...bili,
    id: "00000000-0000-4000-8000-000000000064",
    external_id: "654321",
    profile_url: "https://space.bilibili.com/654321",
    revision: 1,
    live_enabled: false,
    publication_enabled: false,
    room_binding_state: "UNRESOLVED",
    room_id_source: null,
    room_id: null,
    room_checked_at: null,
    live_status: "UNKNOWN",
  };
  const writes: unknown[] = [];
  mockPlatformAuth();
  server.use(
    http.post(profile + "/accounts/:id/replace", async ({ params, request }) => {
      writes.push([params.id, request.headers.get("If-Match"), await request.json()]);
      if (writes.length === 1)
        return HttpResponse.json({ detail: "该账号已归属其他博主" }, { status: 409 });
      data.accounts = [replacement, douyin];
      return HttpResponse.json(replacement);
    }),
  );
  openDirectory(data);
  await user.click(await screen.findByRole("link", { name: "查看B站账号设置" }));
  const change = await screen.findByRole("button", { name: "更换抖音账号" });
  await waitFor(() => expect(change).toBeEnabled());
  await user.click(change);
  const blocked = within(await screen.findByRole("dialog", { name: "更换抖音账号" }));
  expect(await blocked.findByRole("button", { name: "检查抖音授权" })).toBeVisible();
  expect(blocked.getByRole("button", { name: "核验并更换" })).toBeDisabled();
  await user.click(blocked.getByRole("button", { name: "取消" }));
  expect(writes).toEqual([]);

  await user.click(screen.getByRole("button", { name: "更换B站账号" }));
  const dialog = within(await screen.findByRole("dialog", { name: "更换B站账号" }));
  const input = await dialog.findByRole("textbox", { name: "新B站主页" });
  const submit = dialog.getByRole("button", { name: "核验并更换" });
  const conflict = "https://space.bilibili.com/112233";
  await user.click(input);
  await user.paste(conflict);
  await user.click(submit);
  expect(await dialog.findByRole("alert")).toHaveTextContent("该账号已归属其他博主");
  expect(input).toHaveValue(conflict);
  expect(screen.getByText("UID · 123456")).toBeInTheDocument();
  expect(screen.getByText("4567")).toBeInTheDocument();

  await user.clear(input);
  await user.paste(replacement.profile_url);
  await user.click(submit);
  expect(await screen.findByText("UID · 654321")).toBeVisible();
  expect(writes).toEqual(
    [conflict, replacement.profile_url].map((url) => [
      bili.id,
      '"account-revision-7"',
      { platform: "bilibili", profile_url: url },
    ]),
  );
  expect(screen.queryByText("UID · 123456")).toBeNull();
  expect(screen.queryByText("4567")).toBeNull();
  expect(screen.getByRole("group", { name: "标准直播间" })).toHaveTextContent("未绑定");
  const updated = within(screen.getByRole("group", { name: "B站监控设置" }));
  expect(updated.getByRole("checkbox")).not.toBeChecked();
  expect(updated.getByRole("button", { name: "开启直播监控" })).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  const other = within(screen.getByRole("group", { name: "抖音监控设置" }));
  expect(other.getByRole("checkbox")).toBeChecked();
  expect(other.getByRole("button", { name: "关闭直播监控" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByRole("group", { name: "长期直播间" })).toHaveTextContent("8765");

  await user.click(screen.getByRole("tab", { name: "博主管理" }));
  const link = await screen.findByRole("link", { name: "查看B站账号设置" });
  await waitFor(() =>
    expect(link).toHaveAttribute("href", "/creators/" + creator.id + "#account-" + replacement.id),
  );
  expect(
    within(screen.getByRole("group", { name: "B站账号" })).getAllByText("未开启"),
  ).toHaveLength(2);
  await user.click(link);
  await waitFor(() => expect(document.getElementById("account-" + replacement.id)).toHaveFocus());
});

it("停用和重新启用只改档案状态，保留各平台原有的开关选择", async () => {
  const user = userEvent.setup();
  const data = { creator, accounts: [bili, { ...douyin, live_enabled: false }] };
  const writes: unknown[] = [];
  mockPlatformAuth();
  server.use(
    http.patch(profile, async ({ request }) => {
      writes.push([request.headers.get("If-Match"), await request.json()]);
      data.creator = {
        ...data.creator,
        active: !data.creator.active,
        revision: data.creator.revision + 1,
      };
      return HttpResponse.json(data.creator);
    }),
    http.patch("*/api/v1/accounts/:id", ({ params }) => {
      writes.push(params.id);
      return HttpResponse.json({}, { status: 409 });
    }),
  );
  openDirectory(data);
  await user.click(await screen.findByRole("link", { name: "查看B站账号设置" }));
  await user.click(await screen.findByRole("button", { name: "停用博主" }));
  await user.click(screen.getByRole("button", { name: "确认停用" }));
  const resume = await screen.findByRole("button", { name: "启用博主" });
  await waitFor(() => expect(resume).toBeEnabled());
  expect(screen.getByText(/档案已停用，保留平台设置/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "更换B站账号" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "开启直播监控" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "关闭直播监控" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByRole("checkbox", { name: "B站作品监控" })).toHaveAccessibleDescription(
    "已保存设置，尚未启用采集",
  );
  await user.click(resume);
  await user.click(screen.getByRole("button", { name: "确认启用" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "更换B站账号" })).toBeEnabled());
  expect(writes).toEqual([
    ['"creator-revision-3"', { active: false }],
    ['"creator-revision-4"', { active: true }],
  ]);
  await user.click(screen.getByRole("tab", { name: "博主管理" }));
  expect(await screen.findByRole("group", { name: "B站账号" })).toHaveTextContent("直播监控已开启");
  expect(screen.getByRole("group", { name: "抖音账号" })).toHaveTextContent("直播监控未开启");
});

it("手填房间有号码仍只算已配置，核验成功后才在列表显示已开启", async () => {
  const user = userEvent.setup();
  const manual: Account = {
    ...bili,
    room_id: "789",
    room_id_source: "MANUAL",
    room_binding_state: "UNRESOLVED",
    room_checked_at: null,
    live_status: "UNKNOWN",
  };
  const data = { creator, accounts: [manual] };
  mockPlatformAuth();
  server.use(
    http.post("*/api/v1/accounts/" + bili.id + "/room-binding/refresh", () => {
      const verified = { ...bili, revision: manual.revision + 1 };
      data.accounts = [verified];
      return HttpResponse.json(verified);
    }),
  );
  openDirectory(data);
  const row = await screen.findByRole("group", { name: "B站账号" });
  expect(row).toHaveTextContent("直播监控已配置");
  await user.click(within(row).getByRole("link"));
  const room = within(await screen.findByRole("group", { name: "标准直播间" }));
  expect(room.getByRole("status")).toHaveTextContent("待核验");
  expect(room.getByText("789")).toBeVisible();
  await user.click(await room.findByRole("button", { name: "重新核验直播间" }));
  expect(await screen.findByText("4567")).toBeVisible();
  expect(screen.queryByText("待核验")).toBeNull();
  await user.click(screen.getByRole("tab", { name: "博主管理" }));
  await waitFor(() =>
    expect(screen.getByRole("group", { name: "B站账号" })).toHaveTextContent("直播监控已开启"),
  );
  expect(screen.getByRole("group", { name: "B站账号" })).not.toHaveTextContent(
    /已配置|直播中|录制中/,
  );
});
