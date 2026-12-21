import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import { taskFixture, sessionFixture } from "../test/fixtures";
import { server } from "../test/server";
import { tabIdentity, useLayoutStore } from "../stores/layoutStore";

const id = taskFixture.id;
const cases = [
  {
    kind: "task",
    target: "任务记录",
    path: "tasks",
    list: "任务中心",
    empty: "暂无任务记录",
    api: "tasks",
  },
  {
    kind: "live",
    target: "直播记录",
    path: "live",
    list: "实时直播",
    empty: "暂无直播会话",
    api: "live-sessions",
  },
] as const;
it.each(cases)("$target 进行中禁用删除并说明原因", async ({ kind, path, api, target }) => {
  server.use(
    http.get("*/api/v1/" + api + "/" + id, () =>
      HttpResponse.json(
        kind === "task"
          ? { ...taskFixture, state: "RUNNING" }
          : {
              id,
              creator_id: id,
              content_id: id,
              session_state: "ACTIVE",
              platform_state: "LIVE",
              recording_state: "NOT_RECORDED",
              platform: "douyin",
              detected_at: taskFixture.updated_at,
              recorded_ms: 0,
              lag_ms: null,
              ai_state: "UNKNOWN",
              revision: 2,
            },
      ),
    ),
  );
  window.history.replaceState({}, "", "/" + path + "/" + id);
  render(<App />);
  if (kind === "task") await screen.findByRole("region", { name: "任务内容" });
  else await screen.findByText("本场未录制", {}, { timeout: 5000 });
  if (kind === "task")
    await userEvent.setup().click(screen.getByRole("button", { name: "更多操作" }));
  const trigger = screen.getByRole("button", { name: "删除" + target });
  expect(trigger).toHaveAttribute("aria-disabled", "true");
  const user = userEvent.setup();
  await user.hover(trigger);
  expect(screen.getByRole("tooltip")).toHaveTextContent("尚未结束");
  await user.click(trigger);
  expect(screen.queryByRole("dialog")).toBeNull();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it.each(cases)(
  "$target 可取消删除，失败保留当前标签，确认成功后自动关闭标签并返回列表",
  async ({ kind, target, path, list, empty, api }) => {
    const user = userEvent.setup();
    const url = "*/api/v1/" + api;
    const calls: string[] = [];
    server.use(
      http.get(url + "/" + id, () =>
        HttpResponse.json(
          kind === "task"
            ? { ...taskFixture, state: "SUCCESS", revision: 2, delete_blocker: null }
            : {
                id,
                creator_id: id,
                content_id: id,
                session_state: "CLOSED",
                delete_blocker: null,
                platform_state: "OFFLINE",
                recording_state: "NOT_RECORDED",
                platform: "douyin",
                detected_at: taskFixture.updated_at,
                recorded_ms: 0,
                lag_ms: null,
                ai_state: "UNKNOWN",
                revision: 2,
              },
        ),
      ),
      http.get(url, () => HttpResponse.json({ items: [], next_cursor: null })),
      http.delete(url + "/" + id, ({ request }) => {
        calls.push(String(request.headers.get("If-Match")));
        if (request.headers.get("X-CSRF-Token") !== sessionFixture.csrf_token)
          return new HttpResponse(null, { status: 403 });
        return new HttpResponse(null, { status: calls.length === 1 ? 503 : 204 });
      }),
    );
    const detailPath = "/" + path + "/" + id;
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
    if (kind === "task") await user.click(await screen.findByRole("button", { name: "更多操作" }));
    const trigger = await screen.findByRole("button", { name: "删除" + target }, { timeout: 5000 });
    expect(hasDetailTab()).toBe(true);
    expect(within(screen.getByRole("main")).queryByRole("link", { name: /^返回/ })).toBeNull();
    await user.click(trigger);
    expect(screen.getByRole("dialog")).toHaveTextContent(
      kind === "task" ? "执行历史和任务结果仍保留" : "本场录播文件将永久删除",
    );
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "取消" }));
    expect(calls).toHaveLength(0);
    await user.click(trigger);
    const confirm = screen.getByRole("button", { name: "确认删除" });
    await user.click(confirm);
    expect(await screen.findByText(/删除未确认/)).toBeVisible();
    expect(hasDetailTab()).toBe(true);
    expect(window.location.pathname).toBe(detailPath);
    await user.click(confirm);
    expect(await screen.findByText(empty)).toBeVisible();
    expect(calls).toEqual(Array(2).fill('"' + kind + '-revision-2"'));
    expect(window.location.pathname).toBe("/" + path);
    expect(hasDetailTab()).toBe(false);
    expect(screen.queryByRole("heading", { name: target + "已删除" })).toBeNull();
    expect(screen.getByRole("tab", { name: list })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "内容中心" })).toBeVisible();
  },
  15000,
);

it("删除请求成功时若已切换页面，只关闭被删除对象的标签", async () => {
  const user = userEvent.setup();
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => {
    finish = resolve;
  });
  let started = false;
  const path = "/tasks/" + id;
  server.use(
    http.get("*/api/v1/tasks/" + id, () =>
      HttpResponse.json({ ...taskFixture, state: "SUCCESS", delete_blocker: null }),
    ),
    http.delete("*/api/v1/tasks/" + id, async () => {
      started = true;
      await pending;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  window.history.replaceState({}, "", path);
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "更多操作" }));
  await user.click(await screen.findByRole("button", { name: "删除任务记录" }));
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
  const url = "*/api/v1/tasks/" + id;
  let blocker: string | null = "下游任务尚未结束";
  let deletes = 0;
  server.use(
    http.get(url, () =>
      HttpResponse.json({ ...taskFixture, state: "SUCCESS", delete_blocker: blocker }),
    ),
    http.delete(url, () => {
      deletes++;
      blocker = "任务费用尚未结清，请完成对账。";
      return HttpResponse.json(
        { title: "无法删除", status: 409, detail: blocker, type: "about:blank" },
        { status: 409, headers: { "Content-Type": "application/problem+json" } },
      );
    }),
  );
  window.history.replaceState({}, "", "/tasks/" + id);
  render(<App />);
  const button = () => screen.getByRole("button", { name: "删除任务记录" });
  await screen.findByRole("region", { name: "任务内容" });
  await user.click(screen.getByRole("button", { name: "更多操作" }));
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
