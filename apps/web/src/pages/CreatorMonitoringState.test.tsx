import { render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";

import { App } from "../App";
import type { Account, Creator } from "../api/creators";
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
    expect(row).toHaveTextContent("作品监控仅保存设置，尚未监听");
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
