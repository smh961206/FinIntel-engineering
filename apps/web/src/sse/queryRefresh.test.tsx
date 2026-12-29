import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { expect, it, vi } from "vitest";

import { ProblemError } from "../api/client";
import { App } from "../App";
import { snapshotFixture, taskFixture } from "../test/fixtures";
import { server } from "../test/server";
import { BrowserEventSource } from "../test/setup";
import { QueryEventBridge } from "./queryBridge";

const id = taskFixture.id;
const recording = {
  schema_version: "1",
  epoch: snapshotFixture.epoch,
  event_id: "11",
  occurred_at: "2026-12-14T00:01:00Z",
  object_id: id,
  topic: "live.recording.updated",
  payload: {
    session_id: id,
    recording_state: "RECORDING",
    session_state: "ACTIVE",
    recorded_ms: 1234,
  },
} as const;

it("录制事件与博主事件重叠只重读一次，独立场次和其他内容不受牵连", async () => {
  const client = new QueryClient();
  const bridge = new QueryEventBridge(client);
  const queryFn = vi.fn(() => Promise.resolve({}));
  const observer = new QueryObserver(client, {
    queryKey: ["live", "detail", id],
    queryFn,
    initialData: {},
    staleTime: Infinity,
  });
  const unsubscribe = observer.subscribe(() => {});
  const unrelated = [
    ["live", "detail", "other"],
    ["live", "other", "playback"],
    ["documents", "other", "timeline"],
  ];
  const expected = [
    ["live", "monitors"],
    ["live", "list", { limit: 25 }],
    ["live", id, "playback"],
    ["documents", id, "timeline"],
  ];
  for (const key of [...unrelated, ...expected]) client.setQueryData(key, {});
  bridge.apply(recording);
  bridge.apply({
    ...recording,
    topic: "timeline.updated",
    payload: { content_id: id, document_id: id, version_id: id, base_version_id: null },
  });
  bridge.flushNow();
  for (const key of unrelated) expect(client.getQueryState(key)?.isInvalidated).toBe(false);
  for (const key of expected) expect(client.getQueryState(key)?.isInvalidated).toBe(true);
  expect(queryFn).toHaveBeenCalledTimes(1);
  bridge.apply(recording);
  bridge.apply({
    ...recording,
    topic: "creator.updated",
    payload: { resource_id: id, revision: 1, version_id: null },
  });
  bridge.flushNow();
  expect(queryFn).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(queryFn).toHaveBeenCalledTimes(2));
  unsubscribe();
  bridge.dispose();
});

it("任务事件同步更新费用和账单，保留各凭据、策略历史及运行配置缓存", () => {
  const client = new QueryClient();
  const bridge = new QueryEventBridge(client);
  const root = ["external-services"];
  const usage = [...root, "usage", { limit: 25 }];
  const unchanged = ["financial-credentials", "deepseek-credential", "history", "runtime-config"];
  for (const key of [root, usage, ...unchanged.map((name) => [...root, name])]) {
    client.setQueryData(key, {});
  }
  bridge.apply({
    ...recording,
    topic: "task.updated",
    payload: { task_id: id, state: "RUNNING", attempt_no: 1, progress: 0.5, reason: null },
  });
  bridge.flushNow();
  for (const key of [root, usage]) expect(client.getQueryState(key)?.isInvalidated).toBe(true);
  for (const name of unchanged)
    expect(client.getQueryState([...root, name])?.isInvalidated).toBe(false);
  bridge.dispose();
});

it("隐藏页保留授权和播放更新，合并普通查询，恢复时即使缓存已被旧请求覆盖也会补读", () => {
  const visible = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  const client = new QueryClient();
  const bridge = new QueryEventBridge(client);
  const queryFn = vi.fn(() => Promise.resolve({}));
  const key = ["live", "list"];
  const observer = new QueryObserver(client, {
    queryKey: key,
    queryFn,
    initialData: {},
    staleTime: Infinity,
  });
  const unsubscribe = observer.subscribe(() => {});
  const credentials = ["credentials", "platform"];
  const playback = ["live", id, "playback"];
  for (const entry of [credentials, playback]) client.setQueryData(entry, {});
  bridge.apply({
    ...recording,
    topic: "auth.updated",
    payload: { resource_id: id, revision: 1, version_id: null },
  });
  for (let i = 0; i < 5; i++) {
    bridge.apply(recording);
    bridge.flushNow();
  }
  for (const entry of [credentials, playback])
    expect(client.getQueryState(entry)?.isInvalidated).toBe(true);
  expect(queryFn).not.toHaveBeenCalled();
  client.setQueryData(key, {});
  visible.mockReturnValue("visible");
  bridge.flushNow();
  bridge.flushNow();
  expect(queryFn).toHaveBeenCalledTimes(1);
  unsubscribe();
  bridge.dispose();
});

it("无开播不额外拉取 100 场，标签页恢复后补读监控并按需启动场次查询", async () => {
  const visible = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  let live = false;
  let monitorReads = 0;
  const limits: string[] = [];
  server.use(
    http.get("*/api/v1/live-monitors", () => {
      monitorReads++;
      const monitor = {
        account_id: id,
        creator_id: id,
        platform: "douyin",
        name: "测试",
        state: "LIVE",
      };
      return HttpResponse.json({ items: live ? [monitor] : [] });
    }),
    http.get("*/api/v1/live-sessions", ({ request }) => {
      limits.push(new URL(request.url).searchParams.get("limit") ?? "");
      return HttpResponse.json({ items: [], next_cursor: null });
    }),
  );
  render(<App />);
  await screen.findByText("暂无直播记录");
  await waitFor(() => expect(BrowserEventSource.instances).toHaveLength(1));
  expect(limits).toEqual(["25"]);
  live = true;
  visible.mockReturnValue("hidden");
  act(() => {
    document.dispatchEvent(new Event("visibilitychange", { bubbles: true }));
    BrowserEventSource.instances[0]?.dispatchEvent(
      new MessageEvent(recording.topic, {
        data: JSON.stringify(recording),
        lastEventId: recording.event_id,
      }),
    );
  });
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 180));
  });
  expect(monitorReads).toBe(1);
  visible.mockReturnValue("visible");
  act(() => {
    document.dispatchEvent(new Event("visibilitychange", { bubbles: true }));
  });
  await waitFor(() => expect(limits.filter((value) => value === "100")).toHaveLength(1));
  expect(monitorReads).toBe(2);
  expect(BrowserEventSource.instances).toHaveLength(1);
});

it("快照失败标明上次结果，失权撤下数据，单条事件不能恢复快照", async () => {
  const mount = vi.spyOn(QueryClient.prototype, "mount");
  try {
    render(<App />);
    await waitFor(() => expect(BrowserEventSource.instances).toHaveLength(1));
    const key = ["snapshot"];
    const client: unknown = mount.mock.contexts.find(
      (item) => item instanceof QueryClient && item.getQueryData(key),
    );
    if (!(client instanceof QueryClient)) throw new Error("未取得初始快照");
    const reject = async (error: Error) => {
      await act(async () => {
        await client
          .query({
            queryKey: key,
            staleTime: 0,
            retry: false,
            queryFn: () => Promise.reject(error),
          })
          .catch(() => null);
      });
    };
    await reject(new Error("连接超时"));
    expect(await screen.findByText("刷新异常 · 上次结果")).toBeVisible();
    await reject(
      new ProblemError(
        {
          type: "about:blank",
          title: "禁止访问",
          status: 403,
          code: "FORBIDDEN",
          request_id: "fixture",
          retryable: false,
        },
        null,
      ),
    );
    const bar = screen.getByLabelText("全局状态栏");
    await waitFor(() => expect(bar.textContent.match(/不可用/g)).toHaveLength(2));
    const bridge = new QueryEventBridge(client);
    bridge.apply({
      ...recording,
      topic: "task.updated",
      payload: { task_id: id, state: "RUNNING", attempt_no: 1, progress: 0.5, reason: null },
    });
    bridge.dispose();
    expect(client.getQueryState(key)?.status).toBe("error");
    act(() => {
      client.setQueryData(key, snapshotFixture);
    });
    await waitFor(() => expect(bar).not.toHaveTextContent("不可用"));
    expect(bar).not.toHaveTextContent("上次结果");
  } finally {
    mount.mockRestore();
  }
});

it.each([
  ["任务列表", ["tasks", "list", "active"], "正常"],
  ["任务列表", ["tasks", "list", "active"], "切到后台"],
  ["任务列表", ["tasks", "list", "active"], "结束会话"],
  ["费用概况", ["external-services"], "正常"],
  ["账单", ["external-services", "usage", { limit: 25 }], "正常"],
  ["全局快照", ["snapshot"], "正常"],
  ["直播详情", ["live", "detail", id], "正常"],
  ["直播详情", ["live", "detail", id], "后台播放"],
  ["直播详情", ["live", "detail", id], "结束会话"],
] as const)(
  "%s 读取期间的连续事件不打断在途查询，结束后仅按需补读（%s，%s）",
  async (name, key, mode) => {
    const visible = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const client = new QueryClient();
    const bridge = new QueryEventBridge(client);
    if (mode === "后台播放") visible.mockReturnValue("hidden");
    let finish = () => {};
    const pending = new Promise<number>((resolve) => {
      finish = () => resolve(1);
    });
    const queryFn = vi.fn().mockReturnValueOnce(pending).mockResolvedValue(2);
    const observer = new QueryObserver(client, {
      queryKey: key,
      queryFn,
      initialData: 0,
      staleTime: Infinity,
    });
    const unsubscribe = observer.subscribe(() => {});
    try {
      const first = observer.refetch();
      for (let i = 0; i < 6; i++) {
        if (name === "直播详情" || name === "全局快照") bridge.apply(recording);
        else
          bridge.apply({
            ...recording,
            event_id: String(12 + i),
            topic: "task.updated",
            payload: {
              task_id: id,
              state: "RUNNING",
              attempt_no: 1,
              progress: i / 10,
              reason: null,
            },
          });
        bridge.flushNow();
      }
      expect(queryFn).toHaveBeenCalledTimes(1);
      if (mode === "切到后台") visible.mockReturnValue("hidden");
      if (mode === "结束会话") bridge.dispose();
      finish();
      await first;
      if (mode !== "正常" && mode !== "后台播放") {
        expect(queryFn).toHaveBeenCalledTimes(1);
        if (mode === "结束会话") return;
        visible.mockReturnValue("visible");
        bridge.flushNow();
      }
      await waitFor(() => expect(client.getQueryData(key)).toBe(2));
      expect(queryFn).toHaveBeenCalledTimes(2);
    } finally {
      visible.mockRestore();
      finish();
      unsubscribe();
      bridge.dispose();
      client.clear();
    }
  },
);
