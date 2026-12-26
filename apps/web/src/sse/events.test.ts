import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import { domainEventTopics, parseDomainEvent } from "./events";
import { QueryEventBridge } from "./queryBridge";
import { taskFixture } from "../test/fixtures";
import { compareDecimalStrings } from "../lib/utils";

const taskUpdated = {
  schema_version: "1",
  epoch: "00000000-0000-4000-8000-000000000001",
  event_id: "101",
  occurred_at: "2026-12-14T00:01:00Z",
  object_id: taskFixture.id,
  topic: "task.updated",
  payload: {
    task_id: taskFixture.id,
    state: "RUNNING",
    attempt_no: 1,
    progress: 0.5,
    reason: "worker_running",
  },
} as const;

interface TestTaskPage {
  items: (typeof taskFixture)[];
  next_cursor: string | null;
}

interface TestInfiniteTaskPages {
  pages: TestTaskPage[];
  pageParams: (string | null)[];
}

describe("SSE event contract", () => {
  it("covers all 33 versioned topics and rejects malformed payloads", () => {
    expect(domainEventTopics).toHaveLength(33);
    expect(parseDomainEvent(JSON.stringify(taskUpdated))).not.toBeNull();
    expect(parseDomainEvent(JSON.stringify({ ...taskUpdated, topic: "unknown.event" }))).toBeNull();
    expect(parseDomainEvent(JSON.stringify({ ...taskUpdated, event_id: 101 }))).toBeNull();
  });

  it("compares decimal IDs without Number precision loss", () => {
    expect(compareDecimalStrings("9007199254740993", "9007199254740992")).toBe(1);
    expect(compareDecimalStrings("0009", "10")).toBe(-1);
  });

  it("applies duplicate events idempotently and does not let late events overwrite newer state", () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(["tasks", "list", ""], {
      pages: [{ items: [taskFixture], next_cursor: null }],
      pageParams: [null],
    } satisfies TestInfiniteTaskPages);
    queryClient.setQueryData(["tasks", "overview"], {
      items: [taskFixture],
      next_cursor: null,
    });
    const bridge = new QueryEventBridge(queryClient);

    bridge.apply(taskUpdated);
    bridge.apply(taskUpdated);

    const page = queryClient.getQueryData<TestInfiniteTaskPages>(["tasks", "list", ""]);
    expect(page?.pages[0]?.items).toHaveLength(1);
    expect(page?.pages[0]?.items[0]?.state).toBe("RUNNING");
    expect(page?.pages[0]?.items[0]?.progress).toBe(0.5);
    expect(queryClient.getQueryData<TestTaskPage>(["tasks", "overview"])?.items[0]?.state).toBe(
      "RUNNING",
    );

    bridge.apply({
      ...taskUpdated,
      event_id: "102",
      occurred_at: "2026-12-13T23:59:00Z",
      payload: { ...taskUpdated.payload, state: "FAILED" },
    });
    expect(
      queryClient.getQueryData<TestInfiniteTaskPages>(["tasks", "list", ""])?.pages[0]?.items[0]
        ?.state,
    ).toBe("RUNNING");
    bridge.dispose();
  });
});

it("任务状态变化时同步刷新该任务的执行记录", () => {
  const client = new QueryClient();
  const bridge = new QueryEventBridge(client);
  const key = ["task-attempts", taskFixture.id];
  client.setQueryData(key, { pages: [] });
  client.setQueryData(["task-attempts", "other"], { pages: [] });
  bridge.apply(taskUpdated);
  bridge.flushNow();
  expect(client.getQueryState(key)?.isInvalidated).toBe(true);
  expect(client.getQueryState(["task-attempts", "other"])?.isInvalidated).toBe(false);
  bridge.dispose();
});

it.each(["transcript.segment.created", "transcript.segment.corrected"] as const)(
  "%s 触发直播逐字稿重新读取，保留当前已读内容",
  (topic) => {
    const client = new QueryClient();
    const bridge = new QueryEventBridge(client);
    const id = taskFixture.id;
    const session = ["live", "detail", id];
    const transcript = ["documents", id, "transcript"];
    const timeline = ["documents", id, "timeline"];
    for (const key of [session, transcript, timeline]) client.setQueryData(key, "已读");
    bridge.apply({
      ...taskUpdated,
      topic: "live.recording.interrupted",
      payload: {
        session_id: id,
        session_state: "ACTIVE",
        recording_state: "RECONNECT_WAIT",
        recorded_ms: 1234,
      },
    });
    bridge.flushNow();
    expect(client.getQueryState(session)?.isInvalidated).toBe(true);
    expect(client.getQueryState(transcript)?.isInvalidated).toBe(false);
    bridge.apply({
      ...taskUpdated,
      topic,
      payload: { content_id: id, version_id: id, anchor_id: id, start_ms: 20, end_ms: 1234 },
    });
    bridge.flushNow();
    for (const key of [transcript, timeline]) {
      expect(client.getQueryState(key)?.isInvalidated).toBe(true);
      expect(client.getQueryData(key)).toBe("已读");
    }
    bridge.dispose();
  },
);

it("博主更新后重读场次身份，保留录像索引缓存", () => {
  const client = new QueryClient();
  const bridge = new QueryEventBridge(client);
  const detail = ["live", "detail", taskFixture.id];
  const list = ["live", "list"];
  const playback = ["live", taskFixture.id, "playback"];
  for (const key of [detail, list, playback]) client.setQueryData(key, "已读");
  bridge.apply({
    ...taskUpdated,
    topic: "creator.updated",
    payload: { resource_id: taskFixture.id, revision: 2, version_id: null },
  });
  bridge.flushNow();
  expect(client.getQueryState(detail)?.isInvalidated).toBe(true);
  expect(client.getQueryState(list)?.isInvalidated).toBe(true);
  expect(client.getQueryState(playback)?.isInvalidated).toBe(false);
  bridge.dispose();
});

it("整场报告发布后重读工作台总结，保留已读版本直到查询成功", () => {
  const client = new QueryClient();
  const bridge = new QueryEventBridge(client);
  const id = taskFixture.id;
  const summary = ["documents", id, "summary"];
  client.setQueryData(summary, "旧版");
  bridge.apply({
    ...taskUpdated,
    topic: "report.updated",
    payload: { resource_id: id, version_id: id, revision: 2 },
  });
  bridge.flushNow();
  expect(client.getQueryState(summary)?.isInvalidated).toBe(true);
  expect(client.getQueryData(summary)).toBe("旧版");
  bridge.dispose();
});

it.each(["notification.created", "notification.updated"] as const)(
  "%s 只刷新通知和快照，不影响直播与任务",
  (topic) => {
    const client = new QueryClient();
    const bridge = new QueryEventBridge(client);
    const keys = [
      ["notifications", "list", "unread"],
      ["notifications", "detail", "id"],
      ["notifications", "health"],
      ["snapshot"],
    ];
    for (const key of [...keys, ["live"], ["tasks"]]) client.setQueryData(key, {});
    bridge.apply({
      ...taskUpdated,
      topic,
      payload: { resource_id: taskFixture.id, revision: 2, version_id: null },
    });
    bridge.flushNow();
    for (const key of keys) expect(client.getQueryState(key)?.isInvalidated).toBe(true);
    for (const key of [["live"], ["tasks"]])
      expect(client.getQueryState(key)?.isInvalidated).toBe(false);
    bridge.dispose();
  },
);
