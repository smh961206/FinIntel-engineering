import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../../App";
import { externalServicesFixture, financialCredentialsFixture } from "../../test/fixtures";
import { server } from "../../test/server";

function openSettings(path: string) {
  window.history.replaceState({}, "", "/settings/" + path);
  render(<App />);
  return userEvent.setup();
}

it("旧备份入口直达备份记录，配置目标和任务成功分开，磁盘不可读不显示零", async () => {
  const user = openSettings("backup");
  expect(await screen.findByText("暂无成功记录", {}, { timeout: 5000 })).toBeVisible();
  expect(window.location.pathname + window.location.search).toBe("/settings/storage?tab=backups");
  await user.click(screen.getByText("备份规则与目标"));
  expect(screen.getByText(/保留 7 份日备份、4 份周备份/)).toBeVisible();
  expect(screen.getByText(/恢复验证尚无独立核验记录/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "存储空间" })).toBeNull();
  expect(await screen.findByText(/无法核实录制盘空间/)).toBeVisible();
  expect(screen.queryByRole("meter")).toBeNull();
  await user.click(screen.getByText("保留规则"));
  expect(screen.getByText(/音视频保留 7 天/)).toBeVisible();
  expect(screen.queryByRole("button", { name: /执行清理|删除媒体/ })).toBeNull();
});

it("存储接口缺少登记统计时可重试，展开清理预览前不加载场次", async () => {
  let visits = 0;
  server.use(
    http.get(
      "*/api/v1/system/overview",
      () => HttpResponse.json({ checked_at: "2026-12-29T00:00:00Z", changes: [], media: null }),
      { once: true },
    ),
    http.get("*/api/v1/live-sessions", () => {
      visits++;
      return HttpResponse.json({ items: [], next_cursor: null });
    }),
  );
  const user = openSettings("storage");
  await user.click(await screen.findByRole("button", { name: "重试存储空间" }));
  expect(await screen.findByText("已登记媒体")).toBeVisible();
  expect(visits).toBe(0);
  await user.click(screen.getByRole("button", { name: /清理预览/ }));
  expect(await screen.findByText("没有可查看的直播场次。")).toBeVisible();
  expect(visits).toBe(1);
});

it("访问范围异常时保留退出本机会话，重试后只展示匿名会话的活动时间", async () => {
  server.use(
    http.get(
      "*/api/v1/system/access",
      () => HttpResponse.json({ detail: "private-session-id" }, { status: 503 }),
      { once: true },
    ),
  );
  const user = openSettings("security");
  const retry = await screen.findByRole("button", { name: "重试登录与访问范围" });
  expect(screen.queryByText(/private-session-id/)).toBeNull();
  expect(screen.queryByText("网络与访问")).toBeNull();
  expect(screen.getByRole("button", { name: "退出登录" })).toBeEnabled();
  await user.click(retry);
  expect(await screen.findByText(/密码登录/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "查看" }));
  expect(screen.getAllByText("上次活动")).toHaveLength(1);
  expect(screen.queryByRole("button", { name: /撤销|退出其他/ })).toBeNull();
});

it("从平台定位进入只展示该平台受影响账号和冷却时间，按需读取对应扫码历史", async () => {
  const platforms: (string | null)[] = [];
  const account = "00000000-0000-4000-8000-000000000104";
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          {
            account_id: account,
            platform: "bilibili",
            name: "复盘账号",
            state: "UNKNOWN",
            reason: "LIMITED",
            next_poll_at: "2026-12-29T16:01:00Z",
          },
          { account_id: "other", platform: "douyin", name: "其他监控", state: "OFFLINE" },
        ],
      }),
    ),
    http.get("*/api/v1/system/platform-history", ({ request }) => {
      platforms.push(new URL(request.url).searchParams.get("platform"));
      return HttpResponse.json({
        items: [{ created_at: "2026-12-29T16:01:00Z", state: "confirmed" }],
      });
    }),
  );
  const user = openSettings("platforms?platform=bilibili");
  const region = within(await screen.findByRole("region", { name: "B站访问身份" }));
  expect(await region.findByText("复盘账号")).toBeVisible();
  expect(region.queryByText("其他监控")).toBeNull();
  expect(region.getByText(/冷却后重试/)).toBeVisible();
  expect(region.getByRole("link", { name: "查看监控" })).toHaveAttribute(
    "href",
    "/live?monitor=" + account,
  );
  expect(platforms).toHaveLength(0);
  await user.click(region.getByText("扫码历史"));
  expect(await region.findByText("已确认")).toBeVisible();
  expect(platforms).toEqual(["bilibili"]);
  await user.click(region.getByRole("button", { name: "管理授权" }));
  const panel = within(await screen.findByRole("dialog", { name: "平台授权" }));
  const detail = panel.getByRole("link", { name: "查看平台授权与监控范围" });
  expect(detail).toHaveAttribute("href", "/settings/platforms?platform=bilibili");
  await user.click(detail);
  expect(screen.queryByRole("dialog", { name: "平台授权" })).toBeNull();
  expect(region.getByRole("button", { name: "B站授权详情" })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
});

it("巡检过期不提示正常，已解除筛选带回通知中心", async () => {
  server.use(
    http.get("*/api/v1/notifications/health", () =>
      HttpResponse.json({
        status: "ok",
        active: 0,
        critical: 0,
        unread: 0,
        checked_at: new Date(Date.now() - 300000).toISOString(),
      }),
    ),
  );
  const user = openSettings("health");
  expect(await screen.findByText(/结果缺失或已过期/)).toBeVisible();
  expect(screen.queryByText("当前巡检未发现待处理异常。")).toBeNull();
  await user.click(screen.getByText("已恢复记录"));
  expect(await screen.findByText("暂无已解除记录。")).toBeVisible();
  expect(
    within(screen.getByText("已恢复记录").parentElement as HTMLElement).getByRole("link", {
      name: "通知中心",
    }),
  ).toHaveAttribute("href", "/notifications?filter=resolved");
});

it("运行规则来自当前 API，展开不会发布或获取密钥", async () => {
  const user = openSettings("runtime");
  await user.click(await screen.findByText("更多运行规则"));
  expect(await screen.findByText("4 场")).toBeVisible();
  expect(screen.getByText(/每场最多并行 1 个时间轴任务/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "查看原因" }));
  expect(screen.getByText(/此处不会重启服务或停止录制/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "修改同时录制上限" })).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
});

it.each([
  [true, "本机可读取"],
  [false, "配置异常"],
  [null, "状态待确认"],
] as const)(
  "财经凭据读取结果 %s 与服务已启用分开，只在服务分区改密钥",
  async (readable, result) => {
    const service = {
      credential_fields: ["Token"],
      registration_ids: [],
      model_ids: [],
      category: "financial",
    };
    server.use(
      http.get("*/api/v1/external-services", () =>
        HttpResponse.json({
          ...externalServicesFixture,
          catalog: [
            { ...service, provider: "hithink", key: "hithink.financial", name: "同花顺" },
            { ...service, provider: "longbridge", key: "longbridge.financial", name: "长桥" },
          ],
        }),
      ),
      http.get("*/api/v1/external-services/financial-credentials", () =>
        HttpResponse.json(
          financialCredentialsFixture.map((item) => ({
            ...item,
            revision: 3,
            local_readable: readable,
          })),
        ),
      ),
    );
    const user = openSettings("status");
    expect(screen.queryByRole("region", { name: "常用配置" })).toBeNull();
    await user.click(await screen.findByRole("link", { name: "服务与密钥" }));
    const controls = within(await screen.findByRole("region", { name: "服务与密钥" }));
    const edit = await controls.findByRole("button", { name: "同花顺 管理密钥" });
    expect(controls.getAllByText(result)).toHaveLength(2);
    expect(controls.queryByText("已生效")).toBeNull();
    if (readable) {
      await user.click(controls.getByText("凭据核对与计费说明"));
      await user.click(controls.getByText("同花顺 · 凭据与计费"));
      await user.click(controls.getByText("长桥 · 凭据与计费"));
      expect(controls.getAllByText(/已加密保存 V3，未联网验证/)).toHaveLength(2);
    } else if (readable === false)
      expect(
        controls.getAllByText(/本机无法读取/).filter((el) => !el.closest("details")),
      ).toHaveLength(2);
    else
      expect(
        controls.getAllByText(/尚未核实能否读取/).filter((el) => !el.closest("details")),
      ).toHaveLength(2);
    await user.click(edit);
    const dialog = within(await screen.findByRole("dialog", { name: "同花顺 凭据" }));
    expect(dialog.getByLabelText("Token")).toHaveValue("");
    await user.click(dialog.getByRole("button", { name: "取消" }));
    expect(window.location.pathname).toBe("/settings/providers");
  },
);

it("概况直接展示巡检内容，同一条本人验证与授权合并，不打开通知详情", async () => {
  const verify = {
    id: "v",
    target: "auth",
    platform: "douyin",
    reason: "AUTH_VERIFY",
    title: "抖音需要本人验证",
    body: "当前有 2 个账号的检测暂停。",
    resolved_at: null,
  };
  const audio = {
    ...verify,
    id: "a",
    target: "system",
    platform: null,
    reason: "RECORDING_AUDIO_TAIL",
    title: "尾音需要核听",
    body: "请核对原始录像。",
  };
  let reads = 0;
  server.use(
    http.get("*/api/v1/notifications/health", () =>
      HttpResponse.json({
        status: "attention",
        active: 2,
        critical: 1,
        unread: 2,
        checked_at: new Date().toISOString(),
      }),
    ),
    http.get("*/api/v1/notifications", () =>
      HttpResponse.json({ items: [verify, audio], total: 2, next_cursor: null }),
    ),
    http.get("*/api/v1/notifications/:id", () => {
      reads++;
      return new HttpResponse(null, { status: 404 });
    }),
  );
  openSettings("status");
  expect(await screen.findByText(audio.body)).toBeVisible();
  expect(screen.getAllByText(verify.title)).toHaveLength(1);
  expect(screen.getByText(verify.body)).toBeVisible();
  expect(screen.getByRole("link", { name: "去验证" })).toHaveAttribute(
    "href",
    "/settings/platforms?platform=douyin",
  );
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(reads).toBe(0);
});

it.each(["succeeded", "failed"])("本机恢复证据只对应本次成功备份（%s）", async (state) => {
  const date = "2026-12-29T05:15:00Z";
  server.use(
    http.get("*/api/v1/system/overview", () =>
      HttpResponse.json({
        backup: { created_at: date, finished_at: date, state, local_database_verified_at: date },
        limits: { recordings: 4 },
        checked_at: date,
        changes: [],
        last_backup_at: date,
      }),
    ),
  );
  openSettings("status");
  expect(await screen.findByText(state === "succeeded" ? /恢复已验证/ : /备份成功/)).toBeVisible();
  if (state === "failed") {
    expect(await screen.findByText(/上次备份失败/)).toBeVisible();
    expect(screen.queryByText(/恢复已验证/)).toBeNull();
  }
});

it("清理预览只接受所选场次，续页失败保留选择并按原游标重试", async () => {
  const id = "00000000-0000-4000-8000-000000000055";
  const cursors: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/live-sessions", ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      cursors.push(cursor);
      if (!cursor)
        return HttpResponse.json({
          items: [
            {
              id,
              detected_at: "2026-12-22T13:00:00Z",
              platform: "bilibili",
              creator_name: "本场博主",
            },
          ],
          next_cursor: "page2",
        });
      if (cursors.length === 2) return HttpResponse.json({}, { status: 503 });
      return HttpResponse.json({
        items: [
          {
            id: "other",
            detected_at: "2026-12-21T13:00:00Z",
            platform: "douyin",
            creator_name: "上场博主",
          },
        ],
        next_cursor: null,
      });
    }),
    http.get("*/api/v1/live-sessions/" + id + "/cleanup-preview", () =>
      HttpResponse.json({ session_id: "other" }),
    ),
  );
  const user = openSettings("storage");
  await user.click(await screen.findByRole("button", { name: /清理预览/ }));
  const select = await screen.findByLabelText("选择直播场次");
  await user.selectOptions(select, id);
  expect(await screen.findByText(/清理预览读取失败/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "加载更早场次" }));
  const retry = await screen.findByRole("button", { name: "重试更早场次" });
  expect(select).toHaveValue(id);
  await user.click(retry);
  expect(await screen.findByRole("option", { name: /上场博主/ })).toBeInTheDocument();
  expect(cursors).toEqual([null, "page2", "page2"]);
  expect(select).toHaveValue(id);
});

it("按平台查看请求时拒绝另一平台的场次", async () => {
  server.use(
    http.get("*/api/v1/live-sessions", () =>
      HttpResponse.json({
        items: [{ id: "other", platform: "douyin", creator_name: "其他平台博主" }],
        next_cursor: null,
      }),
    ),
  );
  const user = openSettings("platforms?platform=bilibili");
  await user.click(await screen.findByText("请求与限制"));
  expect(await screen.findByText("直播场次读取失败")).toBeVisible();
  expect(screen.queryByText(/其他平台博主/)).toBeNull();
});

it.each([true, false])("自动备份区分经回读的异盘副本与同盘副本 %s", async (external) => {
  const date = "2026-12-29T05:15:00Z";
  server.use(
    http.get("*/api/v1/system/overview", () =>
      HttpResponse.json({
        backup: {
          created_at: date,
          finished_at: date,
          state: "succeeded",
          local_database_verified_at: date,
          automatic: true,
          off_device_verified: external,
        },
        limits: { recordings: 4 },
        checked_at: date,
        changes: [],
        last_backup_at: date,
      }),
    ),
  );
  openSettings("backup");
  expect(await screen.findByText(/自动备份 ·/)).toBeVisible();
  expect(await screen.findByText(external ? /异盘副本已回读校验/ : /在同一磁盘/)).toBeVisible();
});
