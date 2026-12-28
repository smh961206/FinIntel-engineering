import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import { taskFixture, sessionFixture } from "../test/fixtures";
import { server } from "../test/server";
import { tabIdentity, useLayoutStore } from "../stores/layoutStore";

const id = taskFixture.id;
const live = {
  id,
  creator_id: id,
  content_id: id,
  session_state: "CLOSED",
  platform_state: "OFFLINE",
  recording_state: "NOT_RECORDED",
  platform: "douyin",
  detected_at: taskFixture.updated_at,
  recorded_ms: 0,
  lag_ms: null,
  ai_state: "UNKNOWN",
  revision: 2,
  delete_blocker: null,
};
const url = "*/api/v1/live-sessions";
const detailPath = "/live/" + id;

it("直播记录进行中禁用删除并说明原因", async () => {
  server.use(
    http.get(url + "/" + id, () =>
      HttpResponse.json({
        ...live,
        session_state: "ACTIVE",
        platform_state: "LIVE",
      }),
    ),
  );
  window.history.replaceState({}, "", detailPath);
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "更多操作" }));
  await screen.findByText("本场未录制", {}, { timeout: 5000 });
  const trigger = screen.getByRole("button", { name: "删除直播记录" });
  expect(trigger).toHaveAttribute("aria-disabled", "true");
  const user = userEvent.setup();
  await user.hover(trigger);
  expect(screen.getByRole("tooltip")).toHaveTextContent("尚未结束");
  await user.click(trigger);
  expect(screen.queryByRole("dialog", { name: "删除直播记录？" })).toBeNull();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("直播记录 可取消删除，失败保留当前标签，确认成功后自动关闭标签并返回列表", async () => {
  const user = userEvent.setup();

  const calls: string[] = [];
  server.use(
    http.get(url + "/" + id, () => HttpResponse.json(live)),
    http.get(url, () => HttpResponse.json({ items: [], next_cursor: null })),
    http.delete(url + "/" + id, ({ request }) => {
      calls.push(String(request.headers.get("If-Match")));
      if (request.headers.get("X-CSRF-Token") !== sessionFixture.csrf_token)
        return new HttpResponse(null, { status: 403 });
      return new HttpResponse(null, { status: calls.length === 1 ? 503 : 204 });
    }),
  );

  const hasDetailTab = () =>
    useLayoutStore.getState().tabs.some((tab) => tabIdentity(tab.path) === detailPath);
  useLayoutStore.setState({
    tabs: [
      { path: "/", title: "总览" },
      { path: "/contents", title: "内容中心" },
    ],
  });
  window.history.replaceState({}, "", detailPath + "?source=test");
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "更多操作" }));

  const trigger = await screen.findByRole("button", { name: "删除直播记录" }, { timeout: 5000 });
  expect(hasDetailTab()).toBe(true);
  expect(within(screen.getByRole("main")).queryByRole("link", { name: /^返回/ })).toBeNull();
  await user.click(trigger);
  expect(screen.getByRole("dialog")).toHaveTextContent("本场录播文件将永久删除");
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "取消" }));
  expect(calls).toHaveLength(0);
  await user.click(trigger);
  const confirm = screen.getByRole("button", { name: "确认删除" });
  await user.click(confirm);
  expect(await screen.findByText(/删除未确认/)).toBeVisible();
  expect(hasDetailTab()).toBe(true);
  expect(window.location.pathname).toBe(detailPath);
  await user.click(confirm);
  expect(await screen.findByText("暂无直播会话")).toBeVisible();
  expect(calls).toEqual(Array(2).fill('"live-revision-2"'));
  expect(window.location.pathname).toBe("/live");
  expect(hasDetailTab()).toBe(false);
  expect(screen.queryByRole("heading", { name: "直播记录已删除" })).toBeNull();
  expect(screen.getByRole("tab", { name: "直播中心" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tab", { name: "内容中心" })).toBeVisible();
}, 15000);

it("删除请求成功时若已切换页面，只关闭被删除对象的标签", async () => {
  const user = userEvent.setup();
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => {
    finish = resolve;
  });
  let started = false;
  const path = detailPath;
  server.use(
    http.get(url + "/" + id, () => HttpResponse.json(live)),
    http.delete(url + "/" + id, async () => {
      started = true;
      await pending;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  window.history.replaceState({}, "", path);
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "更多操作" }));
  await user.click(await screen.findByRole("button", { name: "删除直播记录" }));
  await user.click(screen.getByRole("button", { name: "确认删除" }));
  try {
    await waitFor(() => expect(started).toBe(true));
    act(() => {
      window.history.pushState({}, "", "/contents");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(await screen.findByRole("heading", { name: "内容中心" })).toBeVisible();
    finish();
    await waitFor(() =>
      expect(useLayoutStore.getState().tabs.some((tab) => tabIdentity(tab.path) === path)).toBe(
        false,
      ),
    );
    expect(window.location.pathname).toBe("/contents");
    expect(screen.getByRole("tab", { name: "内容中心" })).toHaveAttribute("aria-selected", "true");
  } finally {
    finish();
  }
});

it("下游任务结束后可重新检查，确认期间新增阻碍则停止删除并展示原因", async () => {
  const user = userEvent.setup();
  const endpoint = url + "/" + id;
  let blocker: string | null = "下游任务尚未结束";
  let deletes = 0;
  server.use(
    http.get(endpoint, () => HttpResponse.json({ ...live, delete_blocker: blocker })),
    http.delete(endpoint, () => {
      deletes++;
      blocker = "任务费用尚未结清，请完成对账。";
      return HttpResponse.json(
        { title: "无法删除", status: 409, detail: blocker, type: "about:blank" },
        { status: 409, headers: { "Content-Type": "application/problem+json" } },
      );
    }),
  );
  window.history.replaceState({}, "", detailPath);
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "更多操作" }));
  const button = () => screen.getByRole("button", { name: "删除直播记录" });
  await screen.findByRole("button", { name: "删除直播记录" });
  await user.click(button());
  expect(screen.getByRole("tooltip")).toHaveTextContent("下游任务");
  expect(deletes).toBe(0);
  blocker = null;
  await user.click(button());
  await waitFor(() => expect(button()).not.toHaveAttribute("aria-disabled"));
  await user.click(button());
  const confirm = screen.getByRole("button", { name: "确认删除" });
  await user.click(confirm);
  await waitFor(() =>
    expect(within(screen.getByRole("dialog")).getByRole("alert")).toHaveTextContent("对账"),
  );
  expect(confirm).toBeDisabled();
  expect(deletes).toBe(1);
  await user.click(screen.getByRole("button", { name: "取消" }));
  expect(button()).toHaveAttribute("aria-disabled", "true");
});

it("仅被未外发失败转写阻止时可明确放弃未转写内容并删除", async () => {
  const user = userEvent.setup();
  let deletedUrl = "";
  server.use(
    http.get(url + "/" + id, () =>
      HttpResponse.json({
        ...live,
        delete_blocker: "本场有失败且未生成逐字稿的转写，请重试转写，或确认放弃未转写部分后删除。",
        failed_asr_abandon_count: 8,
      }),
    ),
    http.delete(url + "/" + id, ({ request }) => {
      deletedUrl = request.url;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  window.history.replaceState({}, "", detailPath);
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "更多操作" }));
  const trigger = await screen.findByRole("button", { name: "删除直播记录" }, { timeout: 5000 });
  expect(trigger).not.toHaveAttribute("aria-disabled");
  await user.click(trigger);
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByRole("alert")).toHaveTextContent("8 项失败且未生成逐字稿的转写");
  expect(dialog.getByRole("alert")).toHaveTextContent("对应文本无法恢复");
  await user.click(dialog.getByRole("button", { name: "取消" }));
  expect(deletedUrl).toBe("");
  await user.click(trigger);
  await user.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "放弃未转写内容并删除",
    }),
  );
  await waitFor(() => expect(deletedUrl).not.toBe(""));
  expect(new URL(deletedUrl).searchParams.get("abandon_failed_asr")).toBe("true");
});
