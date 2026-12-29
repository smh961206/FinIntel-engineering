import { QueryClient } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it, vi } from "vitest";

import { LiveWorkbench } from "./live/LiveWorkbench";
import { activeSessionsByAccount } from "./useLiveSessions";
import { readingText } from "./live/readingExport";
import { TRANSIENT_MEDIA_USE_BLOCKER, liveDetailInterval, livePlaybackInterval } from "../api/live";
import { App } from "../App";
import type { ApiSchemas } from "../api/client";
import { BrowserEventSource } from "../test/setup";
import {
  taskFixture,
  credentialPageFixture,
  healthFixture,
  snapshotFixture,
} from "../test/fixtures";
import { server } from "../test/server";

const session: ApiSchemas["LiveSession"] = {
  id: "abdcbabc-7360-4619-9c25-6cb25dd355f2",
  creator_id: "63438284-fbd9-4583-b548-efc9a184a34a",
  content_id: "05ee4cf3-1f85-40ce-abee-7d14ee0fa0e4",
  platform: "bilibili",
  platform_state: "UNKNOWN",
  session_state: "ACTIVE",
  recording_state: "RECONNECT_WAIT",
  ai_state: "RUNNING",
  started_at: null,
  ended_at: null,
  recorded_ms: 30999,
  lag_ms: null,
  revision: 3,
  detected_at: "2026-12-17T00:00:00Z",
};
const first: ApiSchemas["TranscriptSegment"] = {
  id: "d30e71ee-ca11-47ef-be1e-667f94ab8999",
  part_no: 1,
  sequence_no: 0,
  start_ms: 0,
  end_ms: 30100,
  precision: "SEGMENT",
  raw_version_id: "04ca9466-0eeb-4b03-873a-88a2a540b538",
  corrected_version_id: "3db989a9-46b2-49f5-8473-e420ef2d692d",
  anchor_id: "ed4878e3-4534-4fb7-a13f-bf8359b8ec66",
  text: "第一段已加载",
};
const timeline: ApiSchemas["Timeline"] = {
  content_id: session.content_id,
  version_id: "08caf51d-e8b5-40af-82f4-2946c9abc204",
  entries: [
    {
      entry_key: "412f728a-fcac-4b50-a9a8-2c1e3e130f69",
      position: 0,
      heading: "本周回顾",
      summary: "行业动态",
      state: "OPEN",
      part_no: 1,
      start_ms: 0,
      end_ms: 30100,
      anchor_ids: [first.anchor_id],
    },
  ],
  missing_ranges: [],
};
const directory = "*/api/v1/live-sessions";
const content = "*/api/v1/contents/" + session.content_id;
const detail = http.get(directory + "/" + session.id, () => HttpResponse.json(session));

it("直播会话重新读取被拒绝后清除标题、诊断对话框与操作", async () => {
  let denied = false;
  server.use(
    http.get(directory + "/" + session.id, () =>
      denied
        ? HttpResponse.json({}, { status: 403 })
        : HttpResponse.json({ ...session, title: "受限直播标题", recording_state: "NOT_RECORDED" }),
    ),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "录制诊断" }, { timeout: 5000 }));
  await screen.findByRole("dialog", { name: "录制诊断" });
  expect(screen.getAllByText("受限直播标题").length).toBeGreaterThan(0);
  denied = true;
  const source = BrowserEventSource.instances.at(-1);
  if (!source) throw new Error("没有事件连接");
  act(() => {
    source.dispatchEvent(
      new MessageEvent("stream.reset", { data: JSON.stringify({ reason: "cursor_expired" }) }),
    );
  });
  await screen.findByText("无权查看该直播会话。", {}, { timeout: 5000 });
  expect(screen.queryByText("受限直播标题")).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByRole("button", { name: "录制诊断" })).toBeNull();
  expect(screen.queryByRole("button", { name: "AI 处理进度" })).toBeNull();
});

const missing = () =>
  HttpResponse.json(
    {
      type: "about:blank",
      title: "暂时未找到",
      code: "NOT_FOUND",
      status: 404,
      request_id: "live-test",
      retryable: false,
    },
    { status: 404 },
  );

it("直播资料各自加载，慢请求不误报空态且已到达的逐字稿可阅读", async () => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  server.use(
    detail,
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", async () => {
      await gate;
      return HttpResponse.json(timeline);
    }),
    http.get(directory + "/" + session.id + "/playback", async () => {
      await gate;
      return HttpResponse.json({ session_id: session.id, items: [] });
    }),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  try {
    expect(await screen.findByText(first.text)).toBeVisible();
    expect(screen.getByRole("status", { name: "正在读取时间轴" })).toBeInTheDocument();
    expect(screen.getByText("正在读取录像索引")).toBeInTheDocument();
    expect(
      screen.queryByText(
        /暂无时间轴主题|时间轴数据不可用|缺口信息不可用|录像索引不可用|暂无可回看的内容|正在等待续录片段/,
      ),
    ).toBeNull();
  } finally {
    release();
  }
  expect(await screen.findByText("本周回顾")).toBeVisible();
  expect(await screen.findByText("正在等待续录片段")).toBeVisible();
  expect(screen.getByText(first.text)).toBeVisible();
});

it("会话翻页后进入详情，时间轴失败仍能读稿，单独重试后显示主题", async () => {
  const user = userEvent.setup();
  let ready = false;
  let transcriptCount = 0;
  server.use(
    http.get(directory, ({ request }) =>
      new URL(request.url).searchParams.get("cursor") === "sessions-2"
        ? HttpResponse.json({ items: [session], next_cursor: null })
        : HttpResponse.json({
            items: [{ ...session, id: "be2a7d15-1767-454d-a0bb-b90534c26380" }],
            next_cursor: "sessions-2",
          }),
    ),
    detail,
    http.get(content + "/transcript", () => {
      transcriptCount++;
      return HttpResponse.json({ items: [first], next_cursor: null });
    }),
    http.get(content + "/timeline", () => (ready ? HttpResponse.json(timeline) : missing())),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "下一页" }, { timeout: 5000 }));
  const link = await screen.findByRole("link", { name: /abdcbabc/ });
  expect(screen.queryByRole("link", { name: /be2a7d15/ })).toBeNull();
  await user.click(link);
  expect(await screen.findByText(first.text)).toBeVisible();
  expect(window.location.pathname).toBe("/live/" + session.id);
  expect(screen.queryByText("平台")).toBeNull();
  expect(screen.queryByText("延迟")).toBeNull();
  const retry = await screen.findByRole("button", { name: "重试时间轴" });
  ready = true;
  await user.click(retry);
  expect(await screen.findByText("本周回顾")).toBeInTheDocument();
  expect(transcriptCount).toBe(1);
});

it("逐字稿续页失败保留已读数据和时间轴，重试使用相同游标并去重", async () => {
  const user = userEvent.setup();
  const cursors: (string | null)[] = [];
  const requested: (string | null)[] = [];
  let ready = false;
  server.use(
    detail,
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(content + "/transcript", ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      requested.push(new URL(request.url).searchParams.get("include_raw"));
      cursors.push(cursor);
      if (!cursor) return HttpResponse.json({ items: [first], next_cursor: "segments-2" });
      if (!ready) return missing();
      const second = {
        ...first,
        id: "d1540298-6e01-4ec1-ba9c-64a6e4725d66",
        anchor_id: "972ce79c-1699-4617-b872-372d4a132af2",
        sequence_no: 1,
        start_ms: 30100,
        end_ms: 30999,
        text: "尾段",
      };
      return HttpResponse.json({ items: [first, second], next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "加载更多逐字稿" }));
  const retry = await screen.findByRole("button", { name: "重试逐字稿" });
  expect(screen.getByText(first.text)).toBeVisible();
  expect(screen.getByText("本周回顾")).toBeVisible();
  ready = true;
  await user.click(retry);
  expect(await screen.findByText("尾段")).toBeVisible();
  expect(screen.getAllByRole("article")).toHaveLength(2);
  expect(requested).toEqual(["true", "true", "true"]);
  expect(cursors).toEqual([null, "segments-2", "segments-2"]);
  expect(screen.queryByRole("button", { name: "加载更多逐字稿" })).not.toBeInTheDocument();
});

it("断线续接后遇到事件缺口，重建快照时保留回看分片及其屏内偏移", async () => {
  let cursor = "10";
  let text = first.text;
  let reads = 0;
  server.use(
    detail,
    http.get("*/api/v1/snapshot", () => HttpResponse.json({ ...snapshotFixture, cursor })),
    http.get(content + "/transcript", () => {
      reads++;
      const reading = {
        ...first,
        id: "27b6f3b4-c2ea-4008-b444-6cde2caae37b",
        anchor_id: "1878071c-46e3-49ae-9016-0adb74322d84",
        sequence_no: 1,
        start_ms: 30100,
        end_ms: 60200,
        text: "正在回看的分片",
      };
      return HttpResponse.json({ items: [{ ...first, text }, reading], next_cursor: null });
    }),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  await screen.findByText(first.text);
  const latest = () => {
    const stream = BrowserEventSource.instances.at(-1);
    if (!stream) throw new Error("尚未连接事件流");
    return stream;
  };
  await waitFor(() => expect(latest().url).toContain("after=10"));
  const send = (id: string) => {
    const topic = "transcript.segment.corrected";
    act(() => {
      latest().dispatchEvent(
        new MessageEvent(topic, {
          lastEventId: id,
          data: JSON.stringify({
            schema_version: "1",
            epoch: snapshotFixture.epoch,
            event_id: id,
            occurred_at: "2026-12-17T00:01:00Z",
            object_id: first.id,
            topic,
            payload: {
              content_id: session.content_id,
              version_id: first.raw_version_id,
              anchor_id: first.anchor_id,
              start_ms: 0,
              end_ms: 30100,
            },
          }),
        }),
      );
    });
  };
  text = "校对版本已加载";
  send("11");
  await screen.findByText(text);
  const panel = screen.getByLabelText("逐字稿分片");
  Object.defineProperties(panel, { scrollHeight: { value: 800 }, clientHeight: { value: 200 } });
  const [above, reading] = screen.getAllByRole("article");
  if (!above || !reading) throw new Error("缺少测试分片");
  // 模拟重连后前一段校对文字换行，当前分片向下移动 48px。
  const height = () => (above.textContent.includes("快照重建") ? 148 : 100);
  above.getBoundingClientRect = () => new DOMRect(0, -panel.scrollTop, 300, height());
  reading.getBoundingClientRect = () => new DOMRect(0, height() - panel.scrollTop, 300, 300);
  fireEvent.scroll(panel, { target: { scrollTop: 112 } });
  expect(reading.getBoundingClientRect().top).toBe(-12);
  send("11");
  act(() => {
    latest().close();
    latest().onerror?.(new Event("error"));
  });
  expect(within(screen.getByRole("contentinfo")).getByText("重连中")).toBeVisible();
  expect(screen.queryByRole("button", { name: "更新暂缓" })).toBeNull();
  expect(screen.queryByRole("dialog", { name: "实时更新说明" })).toBeNull();
  expect(screen.getByText(text)).toBeVisible();
  await waitFor(() => expect(latest().url).toContain("after=11"), { timeout: 2500 });
  expect(reads).toBe(2);
  cursor = "14";
  text = "快照重建后已更新";
  send("13");
  await screen.findByText(text);
  await waitFor(() => expect(latest().url).toContain("after=14"));
  expect(screen.queryByText("正在回看")).toBeNull();
  expect(reading).toBeInTheDocument();
  expect(reading.getBoundingClientRect().top).toBe(-12);
});

it("时间轴点击主题不触发逐字稿跨页查找", async () => {
  const user = userEvent.setup();
  const cursors: (string | null)[] = [];
  server.use(
    detail,
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(content + "/transcript", ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      cursors.push(cursor);
      return HttpResponse.json({
        items: cursor === "3" ? [first] : [],
        next_cursor: String(cursors.length + 1),
      });
    }),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "时间轴" }));
  await user.click(await screen.findByText("本周回顾"));
  expect(cursors).toEqual([null]);
});

it.each([
  ["NOT_RECORDED", "未录制", "本场未录制"],
  ["PERMISSION_REVIEW", "需核查权限", "媒体服务器拒绝访问"],
])("直播会话 %s 不读取不存在的逐字稿和时间轴", async (state, label, title) => {
  const user = userEvent.setup();
  const live = {
    ...session,
    platform_state: "LIVE",
    recording_state: state,
    recorded_ms: 0,
    ai_state: "UNKNOWN",
  };
  let reads = 0;
  server.use(
    http.get(directory, () => HttpResponse.json({ items: [live], next_cursor: null })),
    http.get(directory + "/" + live.id, () => HttpResponse.json(live)),
    http.get(content + "/*", () => {
      reads++;
      return missing();
    }),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const link = await screen.findByRole("link", { name: /abdcbabc/ });
  expect(link).toHaveTextContent(`直播中 · ${label}`);
  expect(link).toHaveTextContent(label);
  expect(link).toHaveTextContent("2026/12/17 08:00:00");
  expect(link).not.toHaveTextContent("发现 2026/12/17");
  expect(within(link).queryByRole("button")).toBeNull();
  await user.hover(within(link).getByText(`直播中 · ${label}`));
  expect(screen.getByRole("tooltip")).toHaveTextContent("直播中但未录制");
  await user.click(link);
  expect(await screen.findByRole("heading", { name: title })).toBeVisible();
  const metric = screen.getByLabelText("复制场次编号").closest("header");
  expect(metric).toHaveTextContent("直播中");
  expect(metric).toHaveTextContent("2026/12/17 08:00:00");
  expect(metric).not.toHaveTextContent("发现 2026/12/17");
  expect(screen.queryByRole("region", { name: "直播会话" })).toBeNull();
  expect(metric).toContainElement(screen.getByRole("button", { name: `直播中 · ${label}` }));
  expect(metric).toContainElement(screen.getByRole("alert"));
  expect(reads).toBe(0);
});

it("未生成录制会话时也显示已启用账号的直播状态", async () => {
  window.history.replaceState({}, "", "/live");
  server.use(
    http.get(directory, () => HttpResponse.json({ items: [], next_cursor: null })),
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
    http.get("*/api/v1/creators", ({ request }) =>
      HttpResponse.json(
        new URL(request.url).searchParams.has("cursor")
          ? {
              items: [],
              accounts: [
                {
                  id: "a",
                  creator_id: session.creator_id,
                  platform: "douyin",
                  platform_nickname: "抖音昵称",
                },
              ],
              next_cursor: null,
            }
          : {
              items: [],
              accounts: [
                {
                  id: "b",
                  creator_id: session.creator_id,
                  platform: "bilibili",
                  platform_nickname: "哔站昵称",
                },
              ],
              next_cursor: "2",
            },
      ),
    ),
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          {
            account_id: "a",
            creator_id: session.creator_id,
            name: "示例主播",
            platform: "douyin",
            state: "LIVE",
            reason: null,
            checked_at: session.detected_at,
          },
          {
            account_id: "b",
            creator_id: session.creator_id,
            name: "示例二",
            platform: "bilibili",
            state: "UNKNOWN",
            reason: "AUTH",
          },
        ],
      }),
    ),
  );
  render(<App />);
  expect(await screen.findByText("直播中", { selector: "span" })).toBeVisible();
  expect(screen.queryByRole("button", { name: /刷新/ })).not.toBeInTheDocument();
  const user = userEvent.setup();
  const dy = await screen.findByRole("link", { name: /抖音昵称/ });
  expect(dy).toHaveAttribute("href", "/creators/" + session.creator_id + "#account-a");
  await waitFor(() =>
    expect(dy.closest(".group")?.querySelector("img")).toHaveAttribute(
      "src",
      "/api/v1/accounts/a/avatar",
    ),
  );
  expect(screen.getByRole("button", { name: "查看授权 · 哔站昵称 · B站" })).toBeVisible();
  expect(screen.queryByRole("link", { name: /进入直播 · 哔站昵称/ })).toBeNull();
  expect(screen.getByText("哔站昵称").closest(".group")?.querySelector("img")).toHaveAttribute(
    "src",
    "/api/v1/accounts/b/avatar",
  );
  expect(screen.queryByRole("tooltip")).toBeNull();
  const issue = screen.getByRole("button", {
    name: "待授权",
    description: "请检查平台授权",
  });
  await user.hover(issue);
  expect(screen.getByRole("tooltip")).toHaveTextContent("请检查平台授权");
  await user.unhover(issue);
  await user.click(issue);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("tooltip")).toBeNull();
  expect(screen.queryByText("未开播", { selector: "span" })).not.toBeInTheDocument();
  const filters = within(screen.getByRole("group", { name: "筛选监控账号" }));
  await user.click(filters.getByRole("button", { name: "未开播" }));
  expect(screen.getByText("暂无未开播的账号")).toBeVisible();
  expect(screen.queryByRole("link", { name: /抖音昵称|哔站昵称/ })).toBeNull();
});

it("停止本场录制只针对确认的会话，保留监控设置", async () => {
  const user = userEvent.setup();
  let calls = 0;
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        recording_state: calls ? "STOPPED" : "RECORDING",
        recording_stop_reason: calls ? "MANUAL" : null,
      }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.put(directory + "/" + session.id + "/recording-stop", () => {
      calls++;
      return HttpResponse.json({ state: "STOPPED" });
    }),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  await screen.findByRole("button", { name: "更多操作" });
  expect(screen.queryByRole("button", { name: "停止本场录制" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "更多操作" }));
  await user.click(await screen.findByRole("button", { name: "停止本场录制" }));
  expect(calls).toBe(0);
  await user.click(screen.getByRole("button", { name: "确认停录" }));
  expect(
    await screen.findByRole("button", { name: "直播状态待确认 · 手动停录" }),
  ).toHaveAccessibleDescription(/本场不会自动重录/);
  expect(screen.queryByRole("button", { name: "停止本场录制" })).toBeNull();
  expect(calls).toBe(1);
});

it.each([
  ["RECONNECT_WAIT", "手动停录"],
  ["STOPPING", "封存中"],
])("手停后的 %s 显示实际进度，不再提供重复停录入口", async (state, label) => {
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        recording_state: state,
        platform_state: "LIVE",
        recording_stop_reason: "MANUAL",
      }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(content + "/transcript", () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByText(`直播中 · ${label}`)).toBeVisible();
  expect(screen.queryByText("等待重连")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "更多操作" }));
  expect(screen.queryByRole("button", { name: "停止本场录制" })).toBeNull();
});

it("筛选已加载的直播记录，进入直播详情再返回时保留筛选和搜索", async () => {
  const user = userEvent.setup();
  const ended = {
    ...session,
    id: "e42c62bb-7360-4619-9c25-6cb25dd355f2",
    session_state: "CLOSED",
    platform: "douyin",
    recording_state: "NOT_RECORDED",
    recorded_ms: 0,
    ended_at: "2026-12-17T01:00:00Z",
  };
  server.use(
    http.get(directory, () => HttpResponse.json({ items: [session, ended], next_cursor: null })),
    http.get(directory + "/" + ended.id, () => HttpResponse.json(ended)),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  expect(await screen.findByRole("link", { name: /abdcbabc/ })).toHaveTextContent("00:00:30");
  await user.click(screen.getByRole("button", { name: "已录制" }));
  expect(screen.queryByRole("link", { name: /e42c62bb/ })).toBeNull();
  const input = screen.getByLabelText("搜索直播记录");
  await user.type(input, "抖音");
  expect(screen.getByText("本页记录中没有匹配结果")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "已结束" }));
  await user.click(screen.getByRole("link", { name: /e42c62bb/ }));
  expect(await screen.findByRole("button", { name: "复制场次编号" })).toBeVisible();
  const tab = screen.getByRole("tab", { name: /抖音.*e42c62bb/ });
  expect(tab).toHaveAttribute("aria-selected", "true");
  expect(tab).toHaveTextContent("抖音 12/17 08:00");
  expect(await screen.findByText("本场未录制")).toBeVisible();
  expect(screen.queryByRole("link", { name: "返回直播中心" })).toBeNull();
  await user.click(screen.getByRole("tab", { name: "直播中心" }));
  expect(await screen.findByLabelText("搜索直播记录")).toHaveValue("抖音");
  await waitFor(() => expect(screen.getByRole("link", { name: /e42c62bb/ })).toHaveFocus());
  expect(screen.getByRole("button", { name: "已结束" })).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByLabelText("搜索直播记录"));
  await user.keyboard("{Escape}");
  expect(screen.getByLabelText("搜索直播记录")).toHaveValue("");
});

it("直播列表按详情字段合并状态，并支持标题、账号、时间、状态和时长的多关键词搜索", async () => {
  const failed = {
    ...session,
    title: "夜间市场分析",
    creator_name: "本地博主档案",
    platform_nickname: "独立平台昵称",
    platform: "douyin",
    session_state: "CLOSED",
    platform_state: "OFFLINE",
    recording_state: "FAILED",
    recording_stop_reason: "FAILURE",
    ai_state: "FAILED",
    detected_at: "2026-12-19T01:41:22Z",
    ended_at: "2026-12-19T01:51:49Z",
    recorded_ms: 454000,
  };
  const normal = {
    ...failed,
    id: "e42c62bb-7360-4619-9c25-6cb25dd355f2",
    title: "晨间观察",
    creator_name: "另一个档案",
    platform_nickname: null,
    platform: "bilibili",
    recording_state: "STOPPED",
    recording_stop_reason: "STREAM_ENDED",
    ai_state: "UNKNOWN",
    detected_at: "2026-12-18T01:00:00Z",
    ended_at: "2026-12-18T02:00:00Z",
    recorded_ms: 50000,
  };
  server.use(
    http.get(directory, () => HttpResponse.json({ items: [failed, normal], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const records = within(await screen.findByRole("region", { name: "全部直播记录" }));
  const row = await records.findByRole("link", { name: /夜间市场分析/ });
  const older = records.getByRole("link", { name: /晨间观察/ });
  expect(row).toHaveTextContent("已结束 · 录制失败");
  expect(row).not.toHaveTextContent("AI 处理失败");
  expect(row).not.toHaveTextContent("平台 未开播");
  expect(older).toHaveTextContent("已结束");
  expect(older).not.toHaveTextContent("已停止");
  expect(older).not.toHaveTextContent("未知");
  expect(older).toHaveTextContent("00:00:50");
  const input = records.getByLabelText("搜索直播记录");
  for (const query of [
    "夜间市场分析",
    "独立平台昵称",
    "本地博主档案",
    "#abdcbabc",
    "2026/12/19 09:41",
    "已结束 · 录制失败",
    "抖音 录制失败",
    "00:07:34",
    "AI 处理失败",
  ]) {
    fireEvent.change(input, { target: { value: query } });
    expect(row).toBeVisible();
    expect(older).not.toBeInTheDocument();
  }
  fireEvent.change(input, { target: { value: "B站 晨间" } });
  expect(row).not.toBeInTheDocument();
  expect(records.getByRole("link", { name: /晨间观察/ })).toBeVisible();
});

it("失效直播链接返回直播中心并关闭失效标签", async () => {
  server.use(
    http.get(directory + "/" + session.id, missing),
    http.get(directory, () => HttpResponse.json({ items: [], next_cursor: null })),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByRole("heading", { name: "找不到这场直播" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "返回直播中心" })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "关闭标签页" }));
  expect(await screen.findByText("暂无直播会话")).toBeVisible();
  expect(screen.queryByRole("tab", { name: /直播详情/ })).toBeNull();
});

const broadcasting: ApiSchemas["LiveMonitor"] = {
  creator_id: session.creator_id,
  name: "研究账号",
  account_id: "current-account",
  platform_nickname: "午后观察",
  platform: session.platform,
  state: "LIVE",
  reason: null,
  checked_at: session.detected_at,
  last_success_at: null,
  next_poll_at: null,
};

const confirmedLive: ApiSchemas["LiveSession"] = {
  ...session,
  platform_state: "LIVE",
  avatar_account_id: broadcasting.account_id,
};

it("本场入口只接受身份一致且唯一的有效场次，按最新版本去重", () => {
  const match = (...items: ApiSchemas["LiveSession"][]) =>
    activeSessionsByAccount(
      [broadcasting],
      [{ items, total_count: items.length, next_cursor: null }],
    );
  expect(match(confirmedLive, confirmedLive).get(broadcasting.account_id)).toEqual(confirmedLive);
  expect(match(confirmedLive, { ...confirmedLive, id: "second" }).size).toBe(0);
  expect(
    match(confirmedLive, { ...confirmedLive, revision: 10, session_state: "CLOSED" }).size,
  ).toBe(0);
  expect(match({ ...session, platform_state: "LIVE" }).size).toBe(0);
  expect(match({ ...confirmedLive, avatar_account_id: null }).size).toBe(0);
  expect(match({ ...confirmedLive, avatar_account_id: "former" }).size).toBe(0);
  expect(match({ ...confirmedLive, platform: "douyin" }).size).toBe(0);
  expect(match({ ...confirmedLive, creator_id: "other" }).size).toBe(0);
  expect(match({ ...confirmedLive, platform_state: "UNKNOWN" }).size).toBe(0);
  expect(match({ ...confirmedLive, ended_at: session.detected_at }).size).toBe(0);
});

it("监控卡片只提供设置与记录筛选，场次由记录进入，清除组合筛选不改变监控筛选", async () => {
  const user = userEvent.setup();
  let requests = 0;
  server.use(
    http.get("*/api/v1/live-monitors", () => HttpResponse.json({ items: [broadcasting] })),
    http.get(directory, () => {
      requests++;
      return HttpResponse.json({ items: [confirmedLive], total_count: 1, next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const monitors = await screen.findByRole("region", { name: "直播监控" });
  const panel = within(monitors);
  const listing = screen.getByRole("region", { name: "全部直播记录" });
  const records = within(listing);
  expect(await panel.findByTestId("monitor-status-current-account")).toHaveTextContent("直播中");
  expect(panel.queryByRole("link", { name: /进入直播/ })).toBeNull();
  expect(await records.findByRole("link", { name: /#abdcbabc/ })).toHaveAttribute(
    "href",
    "/live/" + session.id,
  );
  expect(requests).toBe(1);
  expect(panel.getByText("午后观察").closest("a")).toHaveAttribute(
    "href",
    "/creators/" + session.creator_id + "#account-current-account",
  );
  await user.click(panel.getByRole("button", { name: "未开播" }));
  await user.click(panel.getByRole("button", { name: "显示全部账号" }));
  expect(monitors).toHaveFocus();
  await user.click(panel.getByRole("button", { name: "直播中" }));
  await user.click(panel.getByRole("button", { name: "查看直播记录 · 午后观察 · B站" }));
  await user.click(records.getByRole("button", { name: "进行中" }));
  const search = records.getByLabelText("搜索直播记录");
  await user.type(search, "#abdcbabc");
  expect(await records.findByText("共 1 场")).toBeVisible();
  await user.click(records.getByRole("button", { name: "清除筛选" }));
  expect(listing).toHaveFocus();
  expect(search).toHaveValue("");
  expect(records.queryByRole("button", { name: "移除博主和平台筛选" })).toBeNull();
  expect(records.getByRole("button", { name: "全部" })).toHaveAttribute("aria-pressed", "true");
  expect(panel.getByRole("button", { name: "直播中" })).toHaveAttribute("aria-pressed", "true");
});

it("监控账号正在直播时，搜索已结束的记录不再额外查询在播场次", async () => {
  const user = userEvent.setup();
  const history: URLSearchParams[] = [];
  server.use(
    http.get("*/api/v1/live-monitors", () => HttpResponse.json({ items: [broadcasting] })),
    http.get(directory, ({ request }) => {
      const params = new URL(request.url).searchParams;
      history.push(params);
      return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const panel = within(await screen.findByRole("region", { name: "直播监控" }));
  const listing = within(screen.getByRole("region", { name: "全部直播记录" }));
  await user.click(listing.getByRole("button", { name: "已结束" }));
  await user.type(listing.getByLabelText("搜索直播记录"), "过去一周");
  await waitFor(() => expect(history.at(-1)?.get("q")).toBe("过去一周"));
  expect(history.at(-1)?.get("state")).toBe("CLOSED");
  expect(panel.getByTestId("monitor-status-current-account")).toHaveTextContent("直播中");
  expect(panel.queryByRole("link", { name: /进入直播/ })).toBeNull();
  expect(history.some((p) => p.get("state") === "ACTIVE")).toBe(false);
});

it("监控深链展开已收起的监控并显示目标账号，保留右侧历史查询", async () => {
  const user = userEvent.setup();
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          ...Array.from({ length: 7 }, (_, index) => ({
            ...broadcasting,
            account_id: String(index),
            state: "OFFLINE",
          })),
          { ...broadcasting, platform_nickname: "等待确认", state: "UNKNOWN" },
        ],
      }),
    ),
    http.get(directory, () => HttpResponse.json({ items: [], total_count: 0, next_cursor: null })),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const panel = await screen.findByRole("region", { name: "直播监控" });
  const listing = within(screen.getByRole("region", { name: "全部直播记录" }));
  await user.click(within(panel).getByRole("button", { name: "未开播" }));
  await user.click(listing.getByRole("button", { name: "已结束" }));
  await user.type(listing.getByLabelText("搜索直播记录"), "早间");
  await user.click(within(panel).getByRole("button", { name: "收起直播监控" }));
  window.history.pushState({}, "", "/live?monitor=" + broadcasting.account_id);
  fireEvent.popState(window);
  expect(await within(panel).findByText("等待确认")).toBeVisible();
  expect(panel).toHaveFocus();
  expect(within(panel).getByRole("button", { name: "全部" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(listing.getByRole("button", { name: "已结束" })).toHaveAttribute("aria-pressed", "true");
  expect(listing.getByLabelText("搜索直播记录")).toHaveValue("早间");
});

it("同名博主与跨平台场次按身份筛选，折叠监控不影响结果，清除条件后保留搜索", async () => {
  const user = userEvent.setup();
  const monitor = {
    creator_id: session.creator_id,
    name: "海风",
    account_id: "account",
    platform: session.platform,
    state: "LIVE",
    reason: null,
    checked_at: session.detected_at,
  };
  const items = [
    session,
    { ...session, id: "12344321", platform: "douyin" },
    { ...session, id: "56788765", creator_id: "other" },
  ];
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [monitor, { ...monitor, creator_id: "other", account_id: "b", state: "OFFLINE" }],
      }),
    ),
    http.get("*/api/v1/creators", () =>
      HttpResponse.json({ items: [], accounts: [], next_cursor: null }),
    ),
    http.get(directory, () => HttpResponse.json({ items, next_cursor: null })),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const original = await screen.findByRole("link", { name: /abdcbabc/ });
  const choices = await screen.findAllByRole("button", { name: "查看直播记录 · 海风 · B站" });
  expect(choices).toHaveLength(2);
  const [firstChoice] = choices;
  if (!firstChoice) throw new Error("缺少筛选入口");
  await user.click(firstChoice);
  expect(screen.getByRole("region", { name: "全部直播记录" })).toHaveFocus();
  expect(original).toBeVisible();
  expect(screen.queryByRole("link", { name: /12344321|56788765/ })).toBeNull();
  await user.click(screen.getByRole("button", { name: "收起直播监控" }));
  expect(screen.queryByRole("group", { name: "筛选监控账号" })).toBeNull();
  expect(original).toBeVisible();
  const search = screen.getByLabelText("搜索直播记录");
  await user.type(search, "#56788765");
  expect(screen.getByText("本页记录中没有匹配结果")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "移除博主和平台筛选" }));
  expect(screen.getByRole("link", { name: /56788765/ })).toBeVisible();
  expect(search).toHaveValue("#56788765");
  await user.click(screen.getByRole("button", { name: "清空直播搜索" }));
  expect(search).toHaveFocus();
  expect(screen.getByRole("link", { name: /12344321/ })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "展开直播监控" }));
  expect(screen.getByRole("group", { name: "筛选监控账号" })).toBeVisible();
  const filters = within(screen.getByRole("group", { name: "筛选监控账号" }));
  await user.click(filters.getByRole("button", { name: "未开播" }));
  const offline = screen.getByRole("button", { name: "查看直播记录 · 海风 · B站" });
  expect(offline.closest(".group")).toHaveTextContent("未开播");
  expect(
    within(screen.getByRole("region", { name: "直播监控" })).queryByText("直播中", {
      selector: "span",
    }),
  ).toBeNull();
  await user.click(filters.getByRole("button", { name: "全部" }));
  expect(screen.getAllByRole("button", { name: "查看直播记录 · 海风 · B站" })).toHaveLength(2);
});

it("直播记录翻页失败后原地重试，重叠场次按较新版本展示一次", async () => {
  const user = userEvent.setup();
  const cursors: (string | null)[] = [];
  server.use(
    http.get(directory, ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      cursors.push(cursor);
      if (!cursor) return HttpResponse.json({ items: [session], next_cursor: "next" });
      if (cursors.length === 2) return missing();
      return HttpResponse.json({
        items: [
          { ...session, revision: 2, recording_state: "FAILED" },
          { ...session, id: "bbccdde0" },
        ],
        next_cursor: null,
      });
    }),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "下一页" }));
  const retry = await screen.findByRole("button", { name: "重试加载" });
  const row = screen.getByRole("link", { name: /abdcbabc/ });
  expect(row).toBeVisible();
  await user.click(retry);
  expect(await screen.findByRole("link", { name: /bbccdde0/ })).toBeVisible();
  expect(screen.queryByRole("link", { name: /abdcbabc/ })).toBeNull();
  await user.click(screen.getByRole("button", { name: "上一页" }));
  expect(screen.getByRole("link", { name: /abdcbabc/ })).toHaveTextContent("等待重连");
  expect(cursors).toEqual([null, "next", "next"]);
});

it("录像与文稿都为空时按页签展示空状态，保留录制操作", async () => {
  server.use(
    detail,
    http.get(content + "/transcript", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(content + "/timeline", () => HttpResponse.json({ ...timeline, entries: [] })),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByText("暂无逐字稿")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "时间轴" }));
  expect(await screen.findByText("暂无时间轴主题")).toBeVisible();
  expect(screen.getByRole("region", { name: "逐字稿" })).toHaveClass("hidden");
  expect(screen.queryByRole("button", { name: "查看逐字稿" })).toBeNull();
  expect(screen.queryByRole("searchbox")).toBeNull();
  expect(screen.queryByRole("button", { name: /媒体回放/ })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "更多操作" }));
  expect(screen.getByRole("button", { name: "停止本场录制" })).toBeVisible();
});

it("直播记录与详情显示平台标题及本场原账号，历史缺失标题与换绑头像正确展示", async () => {
  const user = userEvent.setup();
  const live = {
    ...session,
    creator_name: "海风档案",
    platform_nickname: "海风财经",
    title: "今日市场观察",
    avatar_account_id: "original",
    recording_state: "NOT_RECORDED",
    recorded_ms: 0,
  };
  const archived = {
    ...live,
    id: "e42c62bb-7360-4619-9c25-6cb25dd355f2",
    avatar_account_id: null,
    platform_nickname: "旧平台昵称",
    title: null,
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
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          {
            account_id: "replacement",
            creator_id: live.creator_id,
            name: "当前监控",
            platform_nickname: "当前平台昵称",
            platform: live.platform,
            state: "LIVE",
            reason: null,
            checked_at: live.detected_at,
          },
        ],
      }),
    ),
    http.get("*/api/v1/creators", () =>
      HttpResponse.json({ items: [], accounts: [], next_cursor: null }),
    ),
    http.get(directory, () => HttpResponse.json({ items: [live, archived], next_cursor: null })),
    http.get(directory + "/" + live.id, () => HttpResponse.json(live)),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const link = await screen.findByRole("link", { name: /abdcbabc/ });
  const history = await screen.findByRole("button", { name: "查看直播记录 · 当前平台昵称 · B站" });
  expect(history).toHaveTextContent("查看直播记录");
  const panel = within(screen.getByRole("region", { name: "直播监控" }));
  expect(panel.getByText("监控设置").closest("a")).toHaveAttribute(
    "href",
    "/creators/" + live.creator_id + "#account-replacement",
  );
  expect(panel.queryByRole("link", { name: /进入直播/ })).toBeNull();
  await user.type(screen.getByLabelText("搜索直播记录"), "海风档案");
  expect(link).toBeVisible();
  await waitFor(() =>
    expect(link.querySelector("img")).toHaveAttribute("src", "/api/v1/accounts/original/avatar"),
  );
  expect(within(link).getByRole("img", { name: "B站" })).toBeVisible();
  const title = within(link).getByText("今日市场观察");
  expect(title).toBeVisible();
  const titleRow = title.parentElement;
  expect(titleRow).toHaveClass("flex-nowrap");
  expect(titleRow).not.toHaveTextContent("海风财经");
  expect(titleRow).not.toHaveTextContent("海风档案");
  expect(titleRow).toHaveTextContent("#abdcbabc");
  const listLogoClass = within(link).getByRole("img", { name: "B站" }).parentElement?.className;
  expect(titleRow?.querySelector("time")).toBeNull();
  expect(titleRow?.nextElementSibling).toHaveTextContent("海风财经");
  const listTime = within(link).getByText("2026/12/17 08:00:00");
  expect(listTime.parentElement).toHaveClass("flex-nowrap", "overflow-x-auto");
  expect(listTime.parentElement).not.toHaveTextContent("发现");
  const older = screen.getByRole("link", { name: /e42c62bb/ });
  expect(older.querySelector("img")).toBeNull();
  expect(within(older).getByText("旧")).toBeVisible();
  expect(within(older).getByText("旧平台昵称")).toBeVisible();
  expect(within(older).queryByText("当前平台昵称")).toBeNull();
  expect(within(older).getByRole("img", { name: "B站" })).toBeVisible();
  expect(within(older).getByText("直播标题未获取")).toBeVisible();
  await user.clear(screen.getByLabelText("搜索直播记录"));
  await user.type(screen.getByLabelText("搜索直播记录"), "海风财经");
  expect(link).toBeVisible();
  expect(older).not.toBeInTheDocument();
  await user.clear(screen.getByLabelText("搜索直播记录"));
  await user.type(screen.getByLabelText("搜索直播记录"), "今日市场观察");
  expect(link).toBeVisible();
  expect(older).not.toBeInTheDocument();
  await user.click(link);
  await screen.findByText("本场未录制");
  const main = screen.getByRole("main");
  const heading = within(main).getByRole("heading", { name: "今日市场观察" });
  expect(
    screen.getByRole("tab", { name: /今日市场观察.*海风财经.*B站.*abdcbabc/ }),
  ).toHaveTextContent("海风财经 12/17 08:00");
  expect(heading).not.toHaveTextContent("直播详情");
  expect(heading.querySelector("time")).toBeNull();
  const header = heading.closest("header");
  if (!header) throw new Error("缺少直播详情页头");
  expect(header).not.toHaveClass("border-b");
  expect(within(header).queryByRole("link", { name: /^返回/ })).toBeNull();
  expect(header.firstElementChild).toContainElement(heading);
  expect(within(header).getByText("海风财经")).toBeVisible();
  expect(within(header).queryByText("海风档案")).toBeNull();
  const platformLogo = within(header).getByRole("img", { name: "B站" });
  expect(platformLogo).toBeVisible();
  expect(platformLogo.parentElement).toHaveClass("[&_svg]:size-4");
  expect(platformLogo.parentElement?.className).toBe(listLogoClass);
  const copyNumber = within(header).getByRole("button", { name: "复制场次编号" });
  const shortNumber = within(header).getByText("#abdcbabc");
  expect(shortNumber.closest("button")).toBeNull();
  expect(shortNumber).toHaveAttribute("title", session.id);
  expect(copyNumber).not.toHaveTextContent("#abdcbabc");
  expect(copyNumber).toHaveClass("hover:bg-accent-soft");
  expect(copyNumber.querySelector(".lucide-copy")).toBeInTheDocument();
  const primary = heading.parentElement?.parentElement;
  const secondary = primary?.nextElementSibling;
  expect(primary).toContainElement(shortNumber);
  expect(primary).toContainElement(copyNumber);
  expect(secondary).toContainElement(platformLogo);
  expect(secondary).toHaveTextContent("海风财经");
  expect(secondary).toHaveTextContent("2026/12/17 08:00:00");
  expect(secondary).not.toHaveTextContent("账号海风财经");
  expect(secondary).toHaveTextContent("发现2026/12/17 08:00:00");
  expect(secondary).not.toContainElement(shortNumber);
  await navigator.clipboard.writeText("原剪贴板内容");
  await user.click(shortNumber);
  expect(await navigator.clipboard.readText()).toBe("原剪贴板内容");
  await user.click(copyNumber);
  expect(await navigator.clipboard.readText()).toBe(session.id);
  expect(copyNumber).toHaveTextContent("已复制");
  expect(copyNumber.querySelector(".lucide-check")).toBeInTheDocument();
  const write = vi
    .spyOn(navigator.clipboard, "writeText")
    .mockRejectedValueOnce(new Error("无权限"));
  try {
    await user.click(copyNumber);
    expect(await screen.findByRole("textbox", { name: "待复制内容" })).toHaveValue(session.id);
    await user.keyboard("{Escape}");
  } finally {
    write.mockRestore();
  }
  expect(header.querySelector("img")).toHaveAttribute("src", "/api/v1/accounts/original/avatar");
  expect(within(header).queryByText("已录时长")).toBeNull();
  expect(main.querySelector("img")).toHaveAttribute("src", "/api/v1/accounts/original/avatar");
  const image = main.querySelector("img");
  if (!image) throw new Error("缺少直播头像");
  fireEvent.error(image);
  expect(main.querySelector("img")).toBeNull();
  expect(within(main).getByText("海")).toBeVisible();
  expect(within(main).getByRole("img", { name: "B站" })).toBeVisible();
});

it("场次缺少平台昵称时列表和详情均明确提示，仍可搜索本地博主名", async () => {
  const user = userEvent.setup();
  const archived = {
    ...session,
    creator_name: "本地博主名称",
    platform_nickname: null,
    avatar_account_id: null,
    session_state: "CLOSED",
    platform_state: "OFFLINE",
    recording_state: "NOT_RECORDED",
    title: "历史市场观察",
    ended_at: "2026-12-17T01:00:00Z",
  };
  server.use(
    http.get(directory, () => HttpResponse.json({ items: [archived], next_cursor: null })),
    http.get(directory + "/" + archived.id, () => HttpResponse.json(archived)),
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          {
            account_id: "replacement",
            creator_id: archived.creator_id,
            name: "本地博主名称",
            platform_nickname: "当前其他账号昵称",
            platform: archived.platform,
            state: "LIVE",
            reason: null,
            checked_at: archived.detected_at,
          },
        ],
      }),
    ),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const row = await screen.findByRole("link", { name: /历史市场观察/ });
  expect(row).toHaveTextContent("平台昵称未获取");
  expect(row).not.toHaveTextContent("本地博主名称");
  expect(row).not.toHaveTextContent("当前其他账号昵称");
  await user.type(screen.getByLabelText("搜索直播记录"), "本地博主名称");
  expect(row).toBeVisible();
  await user.click(row);
  const header = (await screen.findByRole("heading", { name: "历史市场观察" })).closest("header");
  if (!header) throw new Error("缺少直播详情页头");
  expect(header).toHaveTextContent("平台昵称未获取");
  expect(header).not.toHaveTextContent("本地博主名称");
  expect(header).not.toHaveTextContent("当前其他账号昵称");
});

it("录制中逐秒显示估算时长，未生成时间轴不报错", async () => {
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        platform_state: "LIVE",
        recording_state: "RECORDING",
        recorded_ms: 60000,
        recording_estimate_ms: 62000,
      }),
    ),
    http.get(content + "/transcript", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(content + "/timeline", () => new HttpResponse(null, { status: 204 })),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByText("时间轴尚未生成")).toBeInTheDocument();
  expect(screen.getByText("直播期间约每 3～5 分钟生成一次主题更新。")).toBeInTheDocument();
  expect(screen.queryByText(/每 30 秒/)).toBeNull();
  expect(screen.queryByText("时间轴读取失败")).toBeNull();
  const user = userEvent.setup();
  const clock = screen.getByRole("button", { name: "00:01:02" });
  await user.click(clock);
  expect(screen.getByRole("tooltip")).toHaveTextContent(/已确认 00:01:00.*最多领先 35 秒/);
  expect(await screen.findByText("00:01:03", {}, { timeout: 2300 })).toBeInTheDocument();
  expect(clock).toHaveFocus();
  await user.click(clock);
  expect(screen.queryByRole("tooltip")).toBeNull();
});

it("资料全部失败时保留各模块，重试录像索引不触发逐字稿和时间轴请求", async () => {
  const user = userEvent.setup();
  let reads = 0;
  let online = false;
  server.use(
    detail,
    http.get(content + "/transcript", () => {
      reads++;
      return missing();
    }),
    http.get(content + "/timeline", () => {
      reads++;
      return missing();
    }),
    http.get(directory + "/" + session.id + "/playback", () =>
      online ? HttpResponse.json({ session_id: session.id, items: [] }) : missing(),
    ),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  for (const [area, resource] of [
    ["逐字稿", "逐字稿"],
    ["主题时间轴", "时间轴"],
    ["录像索引", "录像索引"],
  ] as const) {
    const panel = await screen.findByRole("region", { name: area });
    expect(await within(panel).findByRole("button", { name: "重试" + resource })).toBeVisible();
  }
  expect(
    screen.queryByText(
      /暂无可回看|暂无逐字稿|时间轴数据不可用|暂无可播放的本地视频|正在等待续录片段/,
    ),
  ).toBeNull();
  const before = reads;
  online = true;
  await user.click(screen.getByRole("button", { name: "重试录像索引" }));
  expect(await screen.findByText("正在等待续录片段")).toBeVisible();
  expect(screen.queryByRole("button", { name: "重试录像索引" })).toBeNull();
  expect(reads).toBe(before);
});

it("直播会话首次读取失败就地重试，恢复后加载工作区", async () => {
  let available = false;
  server.use(
    http.get(directory + "/" + session.id, () =>
      available ? HttpResponse.json(session) : HttpResponse.error(),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  const info = await screen.findByRole("region", { name: "直播会话" }, { timeout: 5000 });
  const retry = within(info).getByRole("button", { name: "重试直播会话" });
  expect(screen.queryByRole("region", { name: "逐字稿" })).toBeNull();
  available = true;
  await userEvent.setup().click(retry);
  expect(await screen.findByText(first.text)).toBeVisible();
  expect(screen.queryByRole("button", { name: "重试直播会话" })).toBeNull();
}, 8000);

it.each([
  {
    session_state: "INTERRUPTED",
    recording_state: "STOPPED",
    recording_stop_reason: "MANUAL" as const,
    caption: "已停止跟踪 · 手动停录",
    description: "已手动停止本场录制",
  },
  {
    session_state: "CLOSED",
    recording_state: "FAILED",
    recording_stop_reason: "FAILURE" as const,
    caption: "已结束 · 录制失败",
    description: "详情请查看录制诊断",
  },
])("直播详情状态与录制结果合并为单个标签 $caption", async ({ caption, description, ...states }) => {
  const user = userEvent.setup();
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        ...states,
        platform_state: "OFFLINE",
        ended_at: session.detected_at,
        ai_state: "UNKNOWN",
      }),
    ),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  const header = (await screen.findByLabelText("复制场次编号")).closest("header");
  if (!header) throw new Error("缺少直播详情页头");
  const summary = within(header);
  const status = summary.getByRole("button", { name: caption });
  expect(status).toBeVisible();
  expect(status).toHaveAccessibleDescription(new RegExp(description));
  for (const separate of caption.split(" · ")) {
    expect(summary.queryByText(separate)).toBeNull();
  }
  expect(summary.getByText("00:00:30")).toBeVisible();
  await user.hover(status);
  expect(summary.getByRole("tooltip")).toHaveTextContent(description);
});

it("已结束场次省略延迟和未知 AI 状态", async () => {
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        session_state: "CLOSED",
        ended_at: session.detected_at,
        recording_state: "NOT_RECORDED",
        ai_state: "UNKNOWN",
      }),
    ),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  const header = (await screen.findByLabelText("复制场次编号")).closest("header");
  if (!header) throw Error("缺少直播详情页头");
  expect(screen.queryByRole("region", { name: "直播会话" })).toBeNull();
  const summary = within(header);
  expect(summary.getByText("已结束")).toBeVisible();
  expect(summary.queryByText("延迟")).toBeNull();
  expect(summary.queryByText("AI 处理")).toBeNull();
});

it.each([
  ["同日", "2026-12-18T04:59:37Z", "2026-12-18T06:34:22Z", "2026/12/18 12:59:37 - 14:34:22"],
  ["跨日", "2026-12-18T15:59:37Z", "2026-12-18T16:34:22Z", "2026/12/18 23:59:37 - 19 00:34:22"],
  ["跨月", "2026-11-30T15:59:37Z", "2026-11-30T16:34:22Z", "2026/11/30 23:59:37 - 12/01 00:34:22"],
  [
    "跨年",
    "2026-12-31T15:59:37Z",
    "2026-12-31T16:34:22Z",
    "2026/12/31 23:59:37 - 2027/01/01 00:34:22",
  ],
])("%s直播列表及详情按北京时间展示精确到秒的起止区间", async (kind, start, end, expected) => {
  const user = userEvent.setup();
  const closed = {
    ...session,
    started_at: kind === "同日" ? null : start,
    detected_at: start,
    ended_at: end,
    session_state: "CLOSED",
    platform_state: "OFFLINE",
    recording_state: "NOT_RECORDED",
    ai_state: "UNKNOWN",
    recorded_ms: 0,
  };
  server.use(
    http.get(directory, () => HttpResponse.json({ items: [closed], next_cursor: null })),
    http.get(directory + "/" + session.id, () => HttpResponse.json(closed)),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const link = await screen.findByRole("link", { name: /abdcbabc/ });
  expect(link).toHaveTextContent(expected);
  expect(link).not.toHaveTextContent("发现 " + expected);
  await user.click(link);
  const header = (await screen.findByLabelText("复制场次编号")).closest("header");
  const separator = expected.indexOf(" - ");
  const expectedStart = expected.slice(0, separator);
  const expectedEnd = expected.slice(separator + 3);
  expect(header).toHaveTextContent(`${closed.started_at ? "开播" : "发现"}${expectedStart}`);
  expect(header).toHaveTextContent("→");
  expect(header).toHaveTextContent(`结束${expectedEnd}`);
});

it.each([null, "录制租约仍有效"])(
  "已停止跟踪的场次按服务端限制决定是否允许删除（%s）",
  async (blocker) => {
    server.use(
      http.get(directory + "/" + session.id, () =>
        HttpResponse.json({
          ...session,
          session_state: "INTERRUPTED",
          ended_at: session.detected_at,
          recording_state: "STOPPED",
          delete_blocker: blocker,
        }),
      ),
    );
    window.history.replaceState({}, "", "/live/" + session.id);
    render(<App />);
    expect(await screen.findByText("已停止跟踪")).toBeVisible();
    expect(screen.getByText("停止跟踪")).toBeVisible();
    expect(screen.getByTitle("停止跟踪 2026/12/17 08:00:00")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "更多操作" }));
    const button = screen.getByRole("button", { name: "删除直播记录" });
    if (blocker) {
      expect(button).toHaveAttribute("aria-disabled", "true");
      fireEvent.mouseEnter(button);
      expect(screen.getByRole("tooltip")).toHaveTextContent(blocker);
    } else {
      await userEvent.click(button);
      expect(await screen.findByRole("dialog", { name: "删除直播记录？" })).toHaveTextContent(
        "确认删除",
      );
    }
  },
);

it("已停止跟踪且无待处理事项时停止轮询，封存或任务未完成时继续刷新", () => {
  const stopped = {
    ...session,
    session_state: "INTERRUPTED",
    recording_state: "STOPPED",
    ai_state: "UNKNOWN",
  };
  expect(liveDetailInterval({ ...stopped, delete_blocker: null })).toBe(false);
  expect(liveDetailInterval({ ...stopped, delete_blocker: "转写未完成" })).toBe(30000);
  expect(liveDetailInterval(stopped)).toBe(30000);
  expect(liveDetailInterval({ ...stopped, session_state: "CLOSED", ai_state: "RUNNING" })).toBe(
    5000,
  );
  expect(liveDetailInterval({ ...stopped, session_state: "CLOSED", ai_state: "SUCCESS" })).toBe(
    false,
  );
  expect(livePlaybackInterval({ ...stopped, ended_at: session.detected_at })).toBe(false);
  expect(livePlaybackInterval(stopped, true)).toBe(5000);
  expect(livePlaybackInterval({ ...stopped, ended_at: session.detected_at }, true)).toBe(5000);
});

it("录像短暂占用时每秒复核删除条件，释放后不沿用关场后的低频状态", () => {
  const closed = {
    ...session,
    session_state: "CLOSED",
    ended_at: session.detected_at,
    recording_state: "STOPPED",
    ai_state: "SUCCESS",
    delete_blocker: TRANSIENT_MEDIA_USE_BLOCKER,
  };
  expect(liveDetailInterval(closed)).toBe(1000);
  expect(
    liveDetailInterval({
      ...closed,
      ai_state: "PARTIAL_SUCCESS",
      analysis_progress: {
        audio_bps: null,
        transcript_bps: null,
        correction_bps: null,
        timeline_bps: null,
        summary_state: "FAILED",
        summary_message: "总结生成失败",
        task_id: null,
      },
    }),
  ).toBe(1000);
  expect(liveDetailInterval({ ...closed, delete_blocker: null })).toBe(false);
  expect(liveDetailInterval({ ...closed, delete_blocker: "本场有已锁定的录像" })).toBe(false);
});

it("录像占用释放后自动复核直播详情并恢复删除", async () => {
  let blocker: string | null = TRANSIENT_MEDIA_USE_BLOCKER;
  const closed = {
    ...session,
    platform_state: "OFFLINE",
    session_state: "CLOSED",
    ended_at: session.detected_at,
    recording_state: "NOT_RECORDED",
    recorded_ms: 0,
    ai_state: "SUCCESS",
  };
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({ ...closed, delete_blocker: blocker }),
    ),
  );
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  try {
    window.history.replaceState({}, "", "/live/" + session.id);
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "更多操作" }));
    const blocked = await screen.findByRole("button", { name: "删除直播记录" });
    expect(blocked).toHaveAttribute("aria-disabled", "true");
    blocker = null;
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "删除直播记录" })).not.toHaveAttribute(
        "aria-disabled",
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "删除直播记录" }));
    expect(await screen.findByRole("dialog", { name: "删除直播记录？" })).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it.each(["STARTING", "RECORDING", "RETRY_WAIT", "RECONNECT_WAIT"])(
  "%s 时详情和播放索引同步每 5 秒更新，停止跟踪或手动停录后降频",
  (recording_state) => {
    const current = { ...session, recording_state };
    for (const interval of [liveDetailInterval, livePlaybackInterval]) {
      expect(interval(current)).toBe(5000);
      expect(interval({ ...current, session_state: "INTERRUPTED" })).toBe(30000);
      expect(interval({ ...current, recording_stop_reason: "MANUAL" })).toBe(30000);
    }
    const closed = { ...current, session_state: "CLOSED", ended_at: session.detected_at };
    expect(liveDetailInterval(closed)).toBe(5000);
    expect(liveDetailInterval({ ...closed, ai_state: "SUCCESS" })).toBe(false);
    expect(livePlaybackInterval(closed)).toBe(false);
  },
);

it("整场搜索查到游标末尾，遇到已有命中仍查后页", async () => {
  const user = userEvent.setup();
  const cursors: (string | null)[] = [];
  server.use(
    detail,
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(content + "/transcript", ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      cursors.push(cursor);
      const i = Number(cursor ?? "0");
      const line = {
        ...first,
        id: "seg" + String(i),
        sequence_no: i,
        start_ms: i * 1000,
        end_ms: (i + 1) * 1000,
        text: i === 0 || i === 6 ? "关键词" + String(i) : "其余内容",
      };
      return HttpResponse.json({ items: [line], next_cursor: i < 6 ? String(i + 1) : null });
    }),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  const search = await screen.findByRole("searchbox", { name: "搜索整场逐字稿" });
  expect(screen.getByRole("button", { name: "复制已加载逐字稿" })).toBeVisible();
  await user.type(search, "关键词");
  expect(screen.getByText("已找到 1 处")).toBeVisible();
  expect(screen.queryByText("1 / 1")).toBeNull();
  expect(await screen.findByText("1 / 2", {}, { timeout: 3000 })).toBeVisible();
  expect(cursors).toEqual([null, "1", "2", "3", "4", "5", "6"]);
  await user.keyboard("{Enter}");
  expect(screen.getAllByRole("article")).toHaveLength(7);
  const active = screen.getAllByRole("article")[6];
  expect(active?.querySelector('[data-active-search-hit="true"]')).toBeInTheDocument();
  expect(active).toHaveTextContent("关键词6");
  await user.keyboard("{Escape}");
  expect(screen.getAllByRole("article")).toHaveLength(7);
  expect(screen.getByRole("button", { name: "复制整场逐字稿" })).toBeVisible();
});

it("搜索未完成时不误报无结果，重试同一游标后继续，保留第一次找到的分片", async () => {
  const user = userEvent.setup();
  const cursors: (string | null)[] = [];
  server.use(
    detail,
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(content + "/transcript", ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      cursors.push(cursor);
      if (!cursor) return HttpResponse.json({ items: [first], next_cursor: "b" });
      if (cursors.length === 2) return missing();
      if (cursor === "b")
        return HttpResponse.json({
          items: [{ ...first, id: "found", start_ms: 35000, end_ms: 44000, text: "末尾命中" }],
          next_cursor: "c",
        });
      return HttpResponse.json({ items: [{ ...first, text: "更早命中" }], next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  await user.type(await screen.findByRole("searchbox"), "命中");
  expect(screen.queryByText("没有找到匹配的内容")).toBeNull();
  const retry = await screen.findByRole("button", { name: "重试逐字稿" });
  expect(screen.getByText("整场搜索未完成")).toBeVisible();
  expect(screen.queryByText("没有找到匹配的内容")).toBeNull();
  await user.click(retry);
  expect(await screen.findByText("2 / 2", {}, { timeout: 3000 })).toBeVisible();
  expect(
    screen.getAllByRole("article")[1]?.querySelector('[data-active-search-hit="true"]'),
  ).toBeInTheDocument();
  expect(cursors).toEqual([null, "b", "b", "c"]);
});

it("重复游标时截断整场搜索并提示重读，避免重复请求", async () => {
  const user = userEvent.setup();
  let calls = 0;
  server.use(
    detail,
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(content + "/transcript", () => {
      calls++;
      return HttpResponse.json({ items: [first], next_cursor: "same" });
    }),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  await user.type(await screen.findByRole("searchbox"), "不在当前页");
  expect(await screen.findByText(/逐字稿分页重复/)).toBeVisible();
  expect(screen.getByRole("button", { name: "重试逐字稿" })).toBeVisible();
  expect(screen.queryByText("没有找到匹配的内容")).toBeNull();
  expect(calls).toBe(2);
});

it("逐字稿导出读到末页，按分片去重，重复游标时不生成残缺文件", async () => {
  let repeat = false;
  const requested: boolean[] = [];
  server.use(
    http.get(content + "/transcript", ({ request }) => {
      requested.push(new URL(request.url).searchParams.has("include_raw"));
      const later = new URL(request.url).searchParams.has("cursor");
      return HttpResponse.json({
        items: later ? [first, { ...first, id: "next", text: "第二页", start_ms: 33000 }] : [first],
        next_cursor: later && !repeat ? null : "next",
      });
    }),
  );
  const data = {
    panel: "逐字稿" as const,
    session,
    lines: [first],
    topics: [],
    gaps: { transcript: [], topics: [] },
    hasMore: true,
  };
  const signal = new AbortController().signal;
  const text = await readingText(data, false, signal);
  expect(requested).not.toContain(true);
  expect(text.split(first.text)).toHaveLength(2);
  expect(text).toContain("00:00:33 第二页");
  repeat = true;
  await expect(readingText(data, true, signal)).rejects.toThrow("分页重复");
});

it("直播记录筛选覆盖等待确认、收尾、停止跟踪与录制异常", async () => {
  const user = userEvent.setup();
  const rows: ApiSchemas["LiveSession"][] = [
    {
      ...session,
      id: "active000-",
      title: "正在直播场次",
      platform_nickname: "直播账号",
      platform_state: "LIVE",
      session_state: "ACTIVE",
      recording_state: "RECORDING",
      recorded_ms: 1200,
    },
    {
      ...session,
      id: "suspect0-",
      title: "等待下播场次",
      platform_nickname: "待确认账号",
      session_state: "SUSPECT_END",
      recording_state: "FAILED",
    },
    {
      ...session,
      id: "final000-",
      title: "正在收尾场次",
      platform_nickname: "收尾账号",
      session_state: "FINALIZING",
      recording_state: "PERMISSION_REVIEW",
    },
    {
      ...session,
      id: "closed00-",
      title: "已结束场次",
      platform_nickname: "结束账号",
      session_state: "CLOSED",
      recording_state: "STOPPED",
      recorded_ms: 5000,
      ended_at: "2026-12-17T01:00:00Z",
    },
    {
      ...session,
      id: "stopped0-",
      title: "停止跟踪场次",
      platform_nickname: "停止账号",
      session_state: "INTERRUPTED",
      recording_state: "INTERRUPTED",
      ended_at: "2026-12-17T01:00:00Z",
    },
  ];
  server.use(http.get(directory, () => HttpResponse.json({ items: rows, next_cursor: null })));
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const region = within(await screen.findByRole("region", { name: "全部直播记录" }));
  await region.findByRole("link", { name: /active00/ });

  await user.click(region.getByRole("button", { name: "进行中" }));
  expect(region.getByRole("link", { name: /active00/ })).toBeVisible();
  expect(region.getByRole("link", { name: /suspect0/ })).toBeVisible();
  expect(region.getByRole("link", { name: /final000/ })).toBeVisible();
  expect(region.queryByRole("link", { name: /closed00/ })).toBeNull();

  await user.click(region.getByRole("button", { name: "已停止跟踪" }));
  expect(region.getByRole("link", { name: /stopped0/ })).toBeVisible();
  expect(region.queryByRole("link", { name: /active00/ })).toBeNull();

  await user.click(region.getByRole("button", { name: "录制异常" }));
  expect(region.getByRole("link", { name: /suspect0/ })).toBeVisible();
  expect(region.getByRole("link", { name: /final000/ })).toBeVisible();
  expect(region.getByRole("link", { name: /stopped0/ })).toBeVisible();
  expect(region.queryByRole("link", { name: /active00/ })).toBeNull();
});

it("从详情返回后已开始操作搜索框，迟到的直播记录不能抢走输入焦点", async () => {
  const user = userEvent.setup();
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  server.use(
    detail,
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(directory, async () => {
      await gate;
      return HttpResponse.json({ items: [session], next_cursor: null });
    }),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  await screen.findByRole("button", { name: "复制场次编号" });
  act(() => {
    window.history.pushState({}, "", "/live");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  const search = await screen.findByLabelText("搜索直播记录");
  await user.click(search);
  expect(search).toHaveFocus();
  release();
  await screen.findByRole("link", { name: /abdcbabc/ });
  await act(async () => {
    await new Promise((resolve) => window.setTimeout(resolve, 50));
  });
  await user.keyboard("远端年度");
  expect(search).toHaveFocus();
  expect(search).toHaveValue("远端年度");
});

it("直播记录搜索把关键词发给服务端并返回首屏之外的匹配场次", async () => {
  const user = userEvent.setup();
  const remote = {
    ...session,
    id: "remote00-",
    title: "远端年度复盘",
    platform_nickname: "远端账号",
    session_state: "CLOSED",
  };
  const queries: string[] = [];
  server.use(
    http.get(directory, ({ request }) => {
      const q = new URL(request.url).searchParams.get("q") ?? "";
      if (q) queries.push(q);
      return HttpResponse.json({
        items: q === "远端年度" ? [remote] : [{ ...session, title: "首屏场次" }],
        next_cursor: null,
      });
    }),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const region = within(await screen.findByRole("region", { name: "全部直播记录" }));
  await region.findByRole("link", { name: /abdcbabc/ });
  await user.type(region.getByLabelText("搜索直播记录"), "远端年度");
  await waitFor(() => expect(queries).toContain("远端年度"));
  expect(await region.findByRole("link", { name: /远端年度复盘/ })).toBeVisible();
});

it("状态未知时右上角角标只显示极简原因，不显示独立提示框或处理入口", async () => {
  server.use(
    http.get("*/api/v1/live-monitors", () =>
      HttpResponse.json({
        items: [
          {
            account_id: "auth-account",
            creator_id: "creator-auth",
            name: "授权博主",
            platform_nickname: "授权账号",
            platform: "douyin",
            state: "UNKNOWN",
            reason: "AUTH",
            checked_at: "2026-12-17T00:01:00Z",
            last_success_at: "2026-12-17T00:00:00Z",
            next_poll_at: null,
          },
          {
            account_id: "binding-account",
            creator_id: "creator-binding",
            name: "绑定博主",
            platform_nickname: "绑定账号",
            platform: "bilibili",
            state: "UNKNOWN",
            reason: "BINDING",
            checked_at: "2026-12-17T00:02:00Z",
            last_success_at: null,
            next_poll_at: null,
          },
          {
            account_id: "retry-account",
            creator_id: "creator-retry",
            name: "重试博主",
            platform: "bilibili",
            state: "UNKNOWN",
            reason: "ERROR",
            failure_detail: "读取直播状态失败",
            consecutive_failures: 4,
            checked_at: "2026-12-17T00:03:00Z",
            last_success_at: null,
            next_poll_at: "2026-12-17T00:05:00Z",
          },
          {
            account_id: "paused-account",
            creator_id: "creator-paused",
            name: "暂停博主",
            platform_nickname: "暂停账号",
            platform: "douyin",
            state: "UNKNOWN",
            reason: "PAUSED",
            checked_at: "2026-12-17T00:03:00Z",
            last_success_at: "2026-12-17T00:00:00Z",
            next_poll_at: "2026-12-17T00:05:00Z",
          },
          {
            account_id: "checking-account",
            creator_id: "creator-checking",
            name: "复核博主",
            platform_nickname: "复核账号",
            platform: "douyin",
            state: "UNKNOWN",
            reason: "AUTH_CHECKING",
            checked_at: "2026-12-19T08:36:26Z",
            last_success_at: "2026-12-19T08:35:24Z",
            next_poll_at: "2026-12-19T08:37:26Z",
          },
        ],
      }),
    ),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  expect(await screen.findByTestId("monitor-status-auth-account")).toHaveTextContent("待授权");
  expect(screen.getByTestId("monitor-status-binding-account")).toHaveTextContent("待核验");
  expect(screen.getByTestId("monitor-status-retry-account")).toHaveTextContent("检测待重试");
  expect(screen.getByTestId("monitor-status-paused-account")).toHaveTextContent("检测暂停");
  expect(screen.getByTestId("monitor-status-paused-account")).not.toHaveTextContent("状态未知");
  expect(screen.getByTestId("monitor-status-checking-account")).toHaveTextContent("授权复核中");
  expect(screen.getByTestId("monitor-status-checking-account")).not.toHaveTextContent(
    /检测失败|结果过期/,
  );
  expect(screen.queryByTestId(/^monitor-details-/)).toBeNull();
  expect(screen.queryByText(/最近成功检测|检查连接|重新开启|检查监控设置/)).toBeNull();
  expect(screen.getByText(/后重试/)).not.toBeVisible();
  expect(screen.queryByRole("button", { name: "处理授权" })).toBeNull();
  expect(screen.queryByRole("link", { name: "核验直播间" })).toBeNull();
  fireEvent.click(screen.getByTestId("monitor-status-retry-account"));
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    /读取直播状态失败.*连续失败 4 次.*08:05.*后重试/,
  );
});

it("仅回放索引报告核验未完成时，诊断弹窗可用且画面无核验浮层", async () => {
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        recording_state: "STOPPED",
        session_state: "CLOSED",
        ended_at: session.detected_at,
      }),
    ),
    http.get(content + "/transcript", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(directory + "/" + session.id + "/playback", () =>
      HttpResponse.json({
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 30000 }],
        media_gap_pending: true,
      }),
    ),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByLabelText("录像播放器")).toBeVisible();
  expect(screen.queryByText(/媒体缺口待核验|尚未核验完成/)).toBeNull();
  await userEvent.setup().click(await screen.findByRole("button", { name: "录制诊断" }));
  await userEvent.click(screen.getByRole("tab", { name: "核验详情" }));
  expect(screen.getByRole("dialog")).toHaveTextContent("回放索引存在待核验的媒体或归档记录");
});

it("录制诊断与处理进度同为页头按钮，分别打开录制核验和任务处理", async () => {
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        recording_stop_reason: "NETWORK",
        analysis_progress: {
          ...closedWithProgress.analysis_progress,
          audio_gap_count: 2,
          audio_gaps: [
            { start_ms: 1056251, end_ms: 1061057 },
            { start_ms: 1069973, end_ms: 1081655 },
          ],
          transcript_gap_count: 0,
        },
        recording_quality: {
          runs: 1,
          last_protocol: "FLV",
          first_media_ms: 1200,
          dns_failed_candidates: 0,
          hls_stalls: 0,
          longest_receipt_interval_ms: null,
          last_recovery_ms: null,
          verified_gap_count: 0,
          verified_gap_ms: 0,
          incomplete: true,
        },
        stage_health: [
          {
            kind: "live_segment.asr",
            stage: "直播转写",
            pending: 0,
            running: 0,
            failures: 0,
            unrecovered_failures: 0,
            reconciling: 0,
            retries: 0,
            last_at: session.detected_at,
            last_task_id: first.id,
            state: "SUCCESS",
            last_error: null,
            issues: [],
          },
        ],
      }),
    ),
    http.get(content + "/transcript", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  const diagnostics = await screen.findByRole("button", { name: "录制诊断" });
  const header = diagnostics.closest("header");
  expect(header).not.toBeNull();
  const processing = within(header as HTMLElement).getByRole("button", {
    name: "AI 处理进度",
  });
  expect(processing).toHaveTextContent("AI 处理进度");
  expect(diagnostics).toHaveClass("h-9", "px-3", "text-sm");
  expect(processing).toHaveClass("h-9", "px-3", "text-sm");
  expect(
    within(header as HTMLElement)
      .getByText("已录时长")
      .closest("header"),
  ).toBe(header);
  expect(within(header as HTMLElement).getByText("已录时长").parentElement).not.toHaveTextContent(
    "录制诊断",
  );
  await userEvent.setup().click(diagnostics);
  const report = screen.getByRole("dialog", { name: "录制诊断" });
  expect(report).toHaveTextContent("暂无已确认缺口");
  await userEvent.click(within(report).getByRole("tab", { name: "核验详情" }));
  expect(report).toHaveTextContent("未登记音频2 处");
  expect(report).toHaveTextContent("00:17:49.973–00:18:01.655");
  expect(report).not.toHaveTextContent("转写失败待处理");
  await userEvent.setup().keyboard("{Escape}");
  await userEvent.setup().click(processing);
  expect(screen.getByRole("dialog", { name: "AI 处理进度" })).toHaveTextContent("直播转写");
});

it("录制诊断在核验进行中显示加载，异常红点打开后消失", async () => {
  const user = userEvent.setup();
  const quality = {
    runs: 1,
    last_protocol: "FLV" as const,
    first_media_ms: 1200,
    dns_failed_candidates: 0,
    hls_stalls: 0,
    longest_receipt_interval_ms: null,
    last_recovery_ms: null,
    verified_gap_count: 0,
    verified_gap_ms: 0,
    incomplete: true,
  };
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        recording_state: "RECORDING",
        recording_validation_state: "PENDING",
        recording_quality: quality,
      }),
    ),
    http.get(content + "/transcript", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  const view = render(<App />);
  const active = await screen.findByRole("button", { name: "录制诊断" });
  expect(active.querySelector("[data-testid=diagnostics-active]")).not.toBeNull();
  expect(active.querySelector("[data-testid=diagnostics-error]")).toBeNull();
  expect(active).toBeEnabled();
  view.unmount();
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        session_state: "CLOSED",
        recording_state: "STOPPED",
        recording_stop_reason: "FAILURE",
        recording_quality: {
          ...quality,
          verified_gap_count: 2,
          verified_gap_ms: 3000,
          video_without_gaps_ms: 60000,
          incomplete: false,
        },
      }),
    ),
  );
  render(<App />);
  const trigger = await screen.findByRole("button", { name: "录制诊断" });
  expect(trigger.querySelector("[data-testid=diagnostics-active]")).toBeNull();
  expect(trigger.querySelector("[data-testid=diagnostics-error]")).not.toBeNull();
  await user.click(trigger);
  expect(trigger.querySelector("[data-testid=diagnostics-error]")).toBeNull();
  expect(screen.getByRole("dialog", { name: "录制诊断" })).toHaveTextContent("已确认 2 处缺失");
  expect(screen.getByText(/扣除片内缺口后/)).toBeVisible();
  expect(screen.getByText(/缺失部分无法回看/)).toBeVisible();
});

it("按服务端全量筛选结果刷新直播总页数，筛选后不沿用上一页游标", async () => {
  const user = userEvent.setup();
  const requests: URLSearchParams[] = [];
  server.use(
    http.get(directory, ({ request }) => {
      const params = new URL(request.url).searchParams;
      requests.push(params);
      const filtered = params.get("state") === "CLOSED";
      const row = { ...session, session_state: "CLOSED", ended_at: "2026-12-17T01:00:00Z" };
      return HttpResponse.json({
        items: [params.has("cursor") ? { ...row, id: "another-id" } : row],
        total_count: filtered ? 26 : 101,
        next_cursor: "next",
      });
    }),
  );
  window.history.replaceState({}, "", "/live");
  render(<App />);
  const records = within(await screen.findByRole("region", { name: "全部直播记录" }));
  expect(await records.findByRole("navigation", { name: "分页" })).toHaveTextContent(
    "共 101 条 · 第 1 / 5 页",
  );
  await user.click(records.getByRole("button", { name: "下一页" }));
  await records.findByText("第 2 / 5 页");
  await user.click(records.getByRole("button", { name: "已结束" }));
  await records.findByText("第 1 / 2 页");
  expect(requests.at(-1)?.get("state")).toBe("CLOSED");
  expect(requests.at(-1)?.has("cursor")).toBe(false);
});

it.each([
  [session.id, "总结", "总结"],
  [session.id, "时间轴", "时间轴"],
  [session.creator_id, "时间轴", "逐字稿"],
  [session.id, "录制诊断", "逐字稿"],
] as const)(
  "文案巡检场次 %s 请求 %s 时只为匹配的正文选中 %s",
  async (noticeSession, livePanel, expected) => {
    const closed: ApiSchemas["LiveSession"] = {
      ...session,
      ai_state: "SUCCESS",
      platform_state: "OFFLINE",
      session_state: "CLOSED",
      ended_at: "2026-12-17T01:00:00Z",
    };
    server.use(
      http.get(directory + "/" + session.id, () => HttpResponse.json(closed)),
      http.get(directory + "/" + session.id + "/playback", () =>
        HttpResponse.json({ session_id: session.id, items: [] }),
      ),
      http.get(content + "/transcript", () =>
        HttpResponse.json({ items: [first], next_cursor: null }),
      ),
      http.get(content + "/timeline", () => HttpResponse.json(timeline)),
      http.get(content + "/live-summary", () => new HttpResponse(null, { status: 204 })),
    );
    window.history.replaceState({ usr: { noticeSession, livePanel } }, "", "/live/" + session.id);
    render(<App />);
    expect(await screen.findByRole("button", { name: expected, pressed: true })).toBeVisible();
    if (expected === "总结") {
      expect(await screen.findByRole("region", { name: "整场总结" })).toBeVisible();
    } else {
      expect(
        await screen.findByText(expected === "时间轴" ? "本周回顾" : first.text),
      ).toBeVisible();
    }
    expect(screen.queryByRole("dialog")).toBeNull();
    const other = expected === "时间轴" ? "逐字稿" : "时间轴";
    await userEvent.click(screen.getByRole("button", { name: other }));
    expect(screen.getByRole("button", { name: other, pressed: true })).toBeVisible();
  },
);

it("任务定位时间轴时，索引先到仍按主题内首个可播位置打开，不误进逐字稿", async () => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  server.use(
    detail,
    http.get(directory + "/" + session.id + "/playback", () =>
      HttpResponse.json({
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: first.id, start_ms: 0, end_ms: 31000 }],
        media_gaps: [
          {
            kind: "GAP",
            segment_id: null,
            start_ms: 2000,
            end_ms: 8009,
            gap_cause: "DISCONNECT",
            gap_precision: "PTS",
          },
        ],
      }),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", async () => {
      await gate;
      return HttpResponse.json({
        ...timeline,
        entries: timeline.entries.map((entry) => ({ ...entry, start_ms: 8000 })),
      });
    }),
  );
  window.history.replaceState(
    { usr: { taskSession: session.id, livePanel: "时间轴", taskStart: 8000 } },
    "",
    "/live/" + session.id,
  );
  render(<App />);
  expect(
    await screen.findByRole("button", { name: "时间轴", pressed: true }, { timeout: 5000 }),
  ).toBeVisible();
  expect(screen.queryByText(/暂无可用录像，未定位/)).toBeNull();
  release();
  expect(await screen.findByLabelText("会话回放位置")).toHaveValue("8009");
  expect(screen.getByRole("button", { name: /本周回顾/ })).toHaveAttribute("aria-current", "time");
});

it("从任务详情进入时可直接打开总结页签", async () => {
  const closed: ApiSchemas["LiveSession"] = {
    ...session,
    ai_state: "SUCCESS",
    platform_state: "OFFLINE",
    session_state: "CLOSED",
    ended_at: "2026-12-17T01:00:00Z",
  };
  render(<LiveWorkbench session={closed} timeline={null} segments={[]} openPanel="总结" />);
  expect(await screen.findByRole("button", { name: "总结" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByRole("region", { name: "整场总结" })).toBeVisible();
});

it("总结读取失败时保留错误，空结果仅提供已有内容的入口", async () => {
  const user = userEvent.setup();
  const closed: ApiSchemas["LiveSession"] = {
    ...session,
    ai_state: "SUCCESS",
    platform_state: "OFFLINE",
    session_state: "CLOSED",
    ended_at: "2026-12-17T01:00:00Z",
  };
  const props = { session: closed, timeline: null, segments: [] };
  const { rerender } = render(<LiveWorkbench {...props} failures={{ summary: "读取失败" }} />);
  await user.click(screen.getByRole("button", { name: /总结/ }));
  const panel = within(screen.getByRole("region", { name: "整场总结" }));
  expect(panel.getByText("读取失败")).toBeVisible();
  expect(panel.queryByText("暂无下播整场总结")).toBeNull();
  rerender(
    <LiveWorkbench
      {...props}
      loading={{ summary: true, transcript: false, timeline: false, playback: false }}
    />,
  );
  expect(panel.getByRole("status", { name: "正在读取整场总结" })).toBeInTheDocument();
  expect(panel.getByRole("status", { name: "正在读取整场总结" }).querySelector("svg")).toBeNull();
  rerender(<LiveWorkbench {...props} />);
  expect(panel.getByRole("heading", { name: "暂无下播整场总结" })).toBeVisible();
  expect(panel.getByRole("status").textContent).toBe("暂无下播整场总结");
  expect(panel.queryByText(/引用原文/)).toBeNull();
  expect(panel.queryByRole("button")).toBeNull();
  rerender(<LiveWorkbench {...props} timeline={timeline} segments={[first]} />);
  await user.click(panel.getByRole("button", { name: "查看时间轴" }));
  expect(screen.getByRole("button", { name: "时间轴" })).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByRole("button", { name: "总结" }));
  rerender(<LiveWorkbench {...props} segments={[first]} />);
  expect(panel.queryByRole("button", { name: "查看逐字稿" })).toBeNull();
  expect(panel.queryByRole("button")).toBeNull();
});

it("仅下播后出现总结，支持键盘切换、整场复制和场次隔离", async () => {
  const user = userEvent.setup();
  const closed: ApiSchemas["LiveSession"] = {
    ...session,
    platform_state: "OFFLINE",
    session_state: "CLOSED",
    ended_at: "2026-12-17T01:00:00Z",
  };
  const block = { heading: "观点", text: "情绪好转", anchor_ids: [first.anchor_id] };
  const summary: ApiSchemas["LiveTranscriptSummary"] = {
    session_id: session.id,
    content_id: session.content_id,
    version: "a".repeat(64),
    title: "市场情绪回顾",
    brief: { ...block, heading: "核心摘要" },
    sections: [block],
    citations: [{ ...first, raw_text: "原稿中的检索词" }],
    partial: true,
    simulated: true,
    limitations: ["未核验"],
    gaps: [{ start_ms: 30100, end_ms: null, precision: "UNKNOWN", reason: "TAIL_UNVERIFIED" }],
    transcribed_bps: 0,
    task_id: null,
  };
  const view = (live: ApiSchemas["LiveSession"], report = summary) => (
    <LiveWorkbench session={live} summary={report} timeline={null} segments={[first]} />
  );
  const { rerender } = render(view(session));
  expect(screen.queryByRole("button", { name: "总结" })).toBeNull();
  rerender(view(closed));
  const tab = screen.getByRole("button", { name: "总结" });
  expect(tab).toHaveAttribute("aria-pressed", "false");
  await user.click(tab);
  expect(screen.getByText("市场情绪回顾")).toBeVisible();
  expect(
    within(screen.getByRole("region", { name: "整场总结" })).queryByText("直播标题未获取"),
  ).toBeNull();
  await user.keyboard("{ArrowRight}");
  expect(
    screen.getByRole("group", { name: "切换工作区" }).querySelector('[aria-pressed="true"]'),
  ).toHaveTextContent("时间轴");
  await user.keyboard("{Home}");
  const reportPanel = within(screen.getByRole("region", { name: "整场总结" }));
  const search = reportPanel.getByRole("searchbox", { name: "搜索整场总结" });
  await user.type(search, "市场");
  expect(reportPanel.getAllByText("市场", { selector: "mark" })[0]).toHaveAttribute("data-current");
  await user.keyboard("{Escape}");
  await user.click(reportPanel.getByRole("button", { name: "复制整场总结" }));
  const copied = await navigator.clipboard.readText();
  expect(copied.split("\n")[0]).toBe("直播标题未获取");
  expect(copied).toContain("市场情绪回顾");
  expect(copied).not.toContain("转写覆盖");
  expect(copied).not.toContain("尾段待核验");
  expect(copied).toContain("情绪好转");
  expect(copied).not.toContain("原稿中的检索词");
  expect(reportPanel.queryByText(/原文 00:00:00|原稿中的检索词|转写覆盖|未核验/)).toBeNull();
  rerender(
    view({
      ...closed,
      analysis_progress: {
        audio_bps: null,
        transcript_bps: null,
        correction_bps: null,
        timeline_bps: null,
        summary_state: "PROCESSING",
        summary_message: "正在生成",
        task_id: null,
      },
    }),
  );
  expect(reportPanel.queryByText("正在生成新版总结，当前显示上一版")).toBeNull();
  expect(reportPanel.getByText("市场情绪回顾")).toBeVisible();
  rerender(view(closed, { ...summary, session_id: "other" }));
  expect(screen.getByText("总结与当前场次不匹配。")).toBeVisible();
  expect(screen.queryByText("市场情绪回顾")).toBeNull();
});

it("事件静默时定时重读逐字稿，已跟到末页时自动接上新增分页", async () => {
  let changed = false;
  const added = {
    ...first,
    id: "27b6f3b4-c2ea-4008-b444-6cde2caae37b",
    anchor_id: "1878071c-46e3-49ae-9016-0adb74322d84",
    sequence_no: 1,
    start_ms: 30100,
    end_ms: 60200,
    text: "静默期间新增的分片",
  };
  server.use(
    detail,
    http.get(content + "/transcript", ({ request }) =>
      HttpResponse.json(
        new URL(request.url).searchParams.get("cursor") === "tail"
          ? { items: [added], next_cursor: null }
          : { items: [first], next_cursor: changed ? "tail" : null },
      ),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
  try {
    window.history.replaceState({}, "", "/live/" + session.id);
    render(<App />);
    await screen.findByText(first.text);
    changed = true;
    await act(async () => vi.advanceTimersByTimeAsync(30000));
    await screen.findByText(added.text, { exact: false });
    expect(screen.queryByRole("button", { name: "加载更多逐字稿" })).not.toBeInTheDocument();
  } finally {
    vi.useRealTimers();
  }
});

it("处理进度分别显示已恢复和待处理统计，不展示具体错误", async () => {
  const user = userEvent.setup();
  const url = directory + "/" + session.id;
  server.use(
    http.get(url, () =>
      HttpResponse.json({
        ...session,
        stage_health: [
          {
            kind: "live_segment.asr",
            stage: "直播转写",
            pending: 2,
            running: 1,
            failures: 3,
            unrecovered_failures: 1,
            reconciling: 5,
            retries: 4,
            last_at: session.detected_at,
            last_task_id: first.id,
            state: "SUCCESS",
            last_error: "ANALYSIS_FAILED",
            issues: [
              {
                task_id: first.id,
                state: "FAILED",
                reason: "ASR_INPUT_INVALID",
                sequence: 0,
                start_ms: 0,
                end_ms: 30100,
                scope: "分片 #0 · 00:00:00–00:00:30.100",
              },
            ],
          },
        ],
        analysis_progress: {
          audio_bps: 9999,
          transcript_bps: 9800,
          correction_bps: null,
          timeline_bps: 7121,
          summary_state: "READY",
          summary_message: "已发布",
          task_id: first.id,
          audio_gaps: Array.from({ length: 15 }, (_, index) => ({
            start_ms: 445000 + index * 20000,
            end_ms: 456000 + index * 20000,
          })),
          audio_gap_count: 15,
        },
      }),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByText(first.text)).toBeVisible();
  const trigger = await screen.findByRole("button", { name: "AI 处理进度" });
  expect(trigger.querySelector("[data-testid=processing-error]")).not.toBeNull();
  await user.click(trigger);
  expect(trigger.querySelector("[data-testid=processing-error]")).toBeNull();
  const modal = within(await screen.findByRole("dialog"));
  const card = modal.getByText("直播转写").closest("li");
  expect(card).toHaveTextContent("重试4");
  expect(card).not.toHaveTextContent("历史异常");
  expect(card).toHaveTextContent("已恢复 2 次");
  expect(card).toHaveTextContent("积压2");
  expect(card).toHaveTextContent("待处理 1 项");
  expect(within(card as HTMLElement).getByRole("link", { name: "查看任务" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=" + session.id + "&kind=live_segment.asr",
  );
  expect(modal.getByText("已发布")).toBeVisible();
  expect(modal.getByRole("link", { name: "已恢复 2 次" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=" + session.id + "&kind=live_segment.asr&metric=recovered",
  );
  expect(modal.getByRole("link", { name: "待处理 1 项" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=" + session.id + "&kind=live_segment.asr&metric=unresolved",
  );
  for (const [label, filter] of [
    ["积压", "metric=pending"],
    ["重试", "metric=retries"],
    ["运行", "state=RUNNING"],
    ["待对账", "metric=reconciling"],
  ] as const) {
    expect(
      within(card as HTMLElement)
        .getByText(label, { selector: "dt" })
        .closest("div")
        ?.querySelector("a"),
    ).toHaveAttribute(
      "href",
      "/tasks?live_session_id=" + session.id + "&kind=live_segment.asr&" + filter,
    );
  }
  expect(modal.queryByText("历史异常 分析未完成")).toBeNull();
  expect(modal.queryByText("最近异常 分析未完成")).toBeNull();
  expect(modal.queryByText("分片 #0 · 00:00:00–00:00:30.100")).toBeNull();
  expect(modal.queryByText("ASR_INPUT_INVALID")).toBeNull();
  expect(modal.queryByRole("link", { name: /^分片 #/ })).toBeNull();
  expect(modal.queryByRole("button", { name: "重试转写" })).toBeNull();
  const coverage = modal.getByRole("region", { name: "已登记媒体覆盖率" });
  expect(coverage).toHaveTextContent("音频覆盖99.99%");
  expect(coverage).not.toHaveTextContent("缺失");
  expect(within(coverage).queryByRole("link")).toBeNull();
  expect(within(coverage).queryByRole("button")).toBeNull();
  expect(modal.queryByText(/缺失 00:/)).toBeNull();
  expect(modal.queryByRole("button", { name: /展开其余|收起缺失区间/ })).toBeNull();
  expect(modal.getByText("逐字稿校对覆盖").closest("div")).toHaveTextContent("暂无数据");
  expect(modal.getByText("71.21%")).toBeVisible();
  expect(modal.queryByText("单独重新处理")).toBeNull();
  expect(modal.queryByLabelText(/分片序号/)).toBeNull();
  expect(modal.queryByRole("button", { name: "重新处理" })).toBeNull();
  expect(modal.queryByRole("button", { name: "预览处理范围" })).toBeNull();
});

it("失败总结显示状态提示，当前处理任务入口保留", async () => {
  const user = userEvent.setup();
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        ai_state: "FAILED",
        stage_health: [],
        task_groups: [],
        analysis_progress: {
          audio_bps: 10000,
          transcript_bps: 10000,
          correction_bps: 10000,
          timeline_bps: 10000,
          summary_state: "FAILED",
          summary_message: "总结发布失败，请核对输入版本和引用。",
          task_id: first.id,
        },
      }),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByText(first.text)).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "AI 处理进度" }));
  const modal = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  expect(modal.getByText("总结发布失败，请核对输入版本和引用。")).toBeVisible();
  const summaryCard = modal.getByText("下播整场总结").closest("li");
  expect(summaryCard).not.toBeNull();
  expect(within(summaryCard as HTMLElement).getByText("失败")).toBeVisible();
  expect(modal.getByRole("link", { name: "查看当前处理任务" })).toHaveAttribute(
    "href",
    `/tasks/${first.id}?from=live&live_session_id=${session.id}`,
  );
  expect(modal.getByRole("link", { name: "查看本场全部任务" })).toBeVisible();
});

it("处理进度弹窗汇总阅读区任务提示和延迟", async () => {
  const user = userEvent.setup();
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        lag_ms: 93000,
        stage_health: [
          {
            kind: "live_segment.correct",
            stage: "逐字稿校对",
            pending: 0,
            running: 0,
            failures: 2,
            unrecovered_failures: 2,
            reconciling: 0,
            retries: 0,
            last_at: session.detected_at,
            last_task_id: first.id,
            state: "FAILED",
            last_error: "CORRECTION_INPUT_INVALID",
            issues: [
              {
                task_id: first.id,
                state: "FAILED",
                reason: "CORRECTION_INPUT_INVALID",
                sequence: 0,
                start_ms: 0,
                end_ms: 30100,
                scope: "分片 #0 · 00:00:00–00:00:30.100",
              },
            ],
          },
          {
            kind: "live.topics",
            stage: "实时主题时间轴",
            pending: 0,
            running: 1,
            failures: 0,
            unrecovered_failures: 0,
            reconciling: 0,
            retries: 0,
            last_at: session.detected_at,
            last_task_id: first.id,
            state: "RUNNING",
            last_error: null,
            issues: [],
          },
        ],
      }),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByText(first.text)).toBeVisible();
  expect(screen.queryByText("校对失败记录（2 项）")).toBeNull();
  const trigger = screen.getByRole("button", { name: "AI 处理进度" });
  expect(trigger.querySelector("[data-testid=processing-error]")).not.toBeNull();
  await user.click(trigger);
  expect(trigger.querySelector("[data-testid=processing-error]")).toBeNull();
  const modal = within(await screen.findByRole("dialog"));
  expect(modal.getByText("逐字稿校对")).toBeVisible();
  expect(modal.queryByRole("link", { name: /已恢复/ })).toBeNull();
  expect(modal.getByRole("link", { name: "待处理 2 项" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=" + session.id + "&kind=live_segment.correct&metric=unresolved",
  );
  expect(modal.getByRole("list", { name: "本场任务状态" })).toBeVisible();
  expect(modal.getByText("逐字稿校对失败")).toBeVisible();
  expect(modal.getByText("实时主题时间轴")).toBeVisible();
  expect(modal.getByText("实时主题时间轴处理中")).toBeVisible();
  expect(modal.getByText("本场 AI 延迟 93.0 秒")).toBeVisible();
  expect(modal.queryByText("本场任务提示")).toBeNull();
  expect(modal.queryByText("校对失败记录（2 项）")).toBeNull();
});

it("本场任务处理中时处理进度按钮显示加载，卡片随新任务更新状态", async () => {
  const user = userEvent.setup();
  let running = true;
  const ended = {
    ...session,
    session_state: "CLOSED" as const,
    recording_state: "STOPPED",
    ended_at: session.detected_at,
    ai_state: "RUNNING",
    lag_ms: null,
  };
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...ended,
        ai_state: running ? "RUNNING" : "SUCCESS",
        stage_health: [
          {
            kind: "live_segment.asr",
            stage: "直播转写",
            pending: running ? 2 : 0,
            running: running ? 1 : 0,
            failures: 0,
            unrecovered_failures: 0,
            reconciling: 0,
            retries: 0,
            last_at: session.detected_at,
            last_task_id: first.id,
            state: running ? "RUNNING" : "SUCCESS",
            last_error: null,
            issues: [],
          },
          {
            kind: "live_segment.correct",
            stage: "逐字稿校对",
            pending: running ? 1 : 0,
            running: 0,
            failures: 0,
            unrecovered_failures: 0,
            reconciling: 0,
            retries: 0,
            last_at: session.detected_at,
            last_task_id: first.id,
            state: running ? "QUEUED" : "SUCCESS",
            last_error: null,
            issues: [],
          },
        ],
      }),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByText(first.text)).toBeVisible();
  const trigger = screen.getByRole("button", { name: "AI 处理进度" });
  expect(trigger.querySelector("[data-testid=processing-active]")).not.toBeNull();
  expect(trigger).toBeEnabled();
  await user.click(trigger);
  const modal = within(await screen.findByRole("dialog"));
  expect(modal.getByText("直播转写处理中，另有 2 项等待处理")).toBeVisible();
  expect(modal.getByText("逐字稿校对等待处理")).toBeVisible();
  expect(modal.queryByText("本场任务提示")).toBeNull();
  running = false;
  await user.keyboard("{Escape}");
  await waitFor(
    () =>
      expect(
        screen
          .getByRole("button", { name: "AI 处理进度" })
          .querySelector("[data-testid=processing-active]"),
      ).toBeNull(),
    { timeout: 8000 },
  );
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const updated = within(await screen.findByRole("dialog"));
  expect(updated.queryByText("直播转写处理中，另有 2 项等待处理")).toBeNull();
  expect(updated.queryByText("逐字稿校对等待处理")).toBeNull();
  expect(updated.getByText("直播转写成功")).toBeVisible();
  expect(updated.getByText("逐字稿校对成功")).toBeVisible();
}, 15000);

it("处理进度展示五个活跃阶段并由下播整场总结承载总结状态", async () => {
  const user = userEvent.setup();
  const labels: Record<string, string> = {
    "live_segment.asr": "直播转写",
    "live_segment.correct": "逐字稿校对",
    "transcript.reading_layout": "语义分段",
    "live.topics": "实时主题时间轴",
    "live.summary": "下播整场总结",
  };
  const rows = Object.entries(labels).map(([kind, stage]) => ({
    kind,
    stage,
    pending: 0,
    running: 0,
    failures: 0,
    unrecovered_failures: 0,
    reconciling: 0,
    retries: 0,
    last_at: session.detected_at,
    last_task_id: first.id,
    state: "SUCCESS",
    last_error: null,
    issues: [],
  }));
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        stage_health: rows,
        analysis_progress: {
          audio_bps: 10000,
          transcript_bps: 10000,
          correction_bps: 10000,
          timeline_bps: 10000,
          summary_state: "READY",
          summary_message: "整场总结已生成。",
          task_id: first.id,
        },
      }),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByText(first.text)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const modal = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  const list = modal.getByRole("list", { name: "本场任务状态" });
  expect(
    Array.from(list.querySelectorAll(":scope > li strong")).map((el) => el.textContent),
  ).toEqual(Object.values(labels));
  expect(modal.getAllByText("下播整场总结")).toHaveLength(1);
  expect(modal.getByText("整场总结已生成。")).toBeVisible();
  const summaryCard = modal.getByText("下播整场总结").closest("li") as HTMLElement;
  expect(within(summaryCard).getByRole("link", { name: "查看任务" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=" + session.id + "&kind=live.summary",
  );
  expect(within(summaryCard).getByRole("link", { name: "查看当前处理任务" })).toHaveAttribute(
    "href",
    `/tasks/${first.id}?from=live&live_session_id=${session.id}`,
  );
  expect(modal.getByRole("link", { name: "查看本场全部任务" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=" + session.id,
  );
});

it("处理进度只按阶段统计错误，不列出失败分片或重试入口", async () => {
  const user = userEvent.setup();
  const issues = Array.from({ length: 5 }, (_, index) => ({
    task_id: `00000000-0000-4000-8000-00000000010${index + 1}`,
    state: "FAILED",
    reason: "ASR_INPUT_INVALID",
    sequence: index,
    start_ms: index * 30000,
    end_ms: (index + 1) * 30000,
    scope: `分片 #${index}`,
    asr_retry_available: true,
  }));
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        stage_health: [
          {
            kind: "live_segment.asr",
            stage: "直播转写",
            pending: 0,
            running: 0,
            failures: 5,
            unrecovered_failures: 5,
            reconciling: 0,
            retries: 0,
            last_at: session.detected_at,
            last_task_id: first.id,
            state: "FAILED",
            last_error: "ASR_INPUT_INVALID",
            issues,
          },
        ],
      }),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  render(<App />);
  expect(await screen.findByText(first.text)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const modal = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  const card = modal.getByText("直播转写").closest("li");
  expect(card).not.toBeNull();
  expect(within(card as HTMLElement).queryByRole("link", { name: /已恢复/ })).toBeNull();
  expect(within(card as HTMLElement).getByRole("link", { name: "待处理 5 项" })).toHaveAttribute(
    "href",
    "/tasks?live_session_id=" + session.id + "&kind=live_segment.asr&metric=unresolved",
  );
  expect(modal.queryByText(/^分片 #/)).toBeNull();
  expect(modal.queryByText("ASR_INPUT_INVALID")).toBeNull();
  expect(modal.queryByRole("link", { name: /^分片 #/ })).toBeNull();
  expect(modal.queryByRole("link", { name: "定位" })).toBeNull();
  expect(modal.queryByRole("button", { name: "重试转写" })).toBeNull();
  expect(modal.queryByRole("button", { name: /展开其余|收起失败分片/ })).toBeNull();
  expect(modal.queryByRole("link", { name: "查看重试任务" })).toBeNull();
});

it("时间轴导出与阅读正文一致，原始数据不变", async () => {
  const topic = {
    entry_key: "topic",
    position: 0,
    heading: "主播回应",
    summary: "本窗主播确认休市。未给出证券、数字或来源。",
    state: "closed",
    part_no: 1,
    start_ms: 1000,
    end_ms: 5000,
    anchor_ids: ["a"],
  };
  const data = {
    panel: "时间轴" as const,
    session,
    lines: [],
    topics: [topic],
    gaps: { topics: [], transcript: [] },
    hasMore: false,
  };
  for (const md of [true, false]) {
    const text = await readingText(data, md, new AbortController().signal);
    expect(text).toContain("博主回应");
    expect(text).toContain("博主确认休市。");
    expect(text).not.toContain("未给出");
  }
  expect(topic.heading).toBe("主播回应");
});

it("后台播放时从处理进度进入任务页，释放遮罩，返回本场恢复焦点和原视频", async () => {
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({
        ...session,
        session_state: "CLOSED",
        ended_at: session.detected_at,
        stage_health: [],
      }),
    ),
    http.get(content + "/transcript", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(directory + "/" + session.id + "/playback", () =>
      HttpResponse.json({
        session_id: session.id,
        items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 30000 }],
      }),
    ),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  const user = userEvent.setup();
  render(<App />);
  const video = await screen.findByLabelText("录像播放器");
  await user.click(screen.getByRole("button", { name: "更多播放选项" }));
  await user.click(screen.getByRole("button", { name: "允许后台播放" }));
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const link = () => screen.getByRole("link", { name: "查看本场全部任务" });
  await user.click(link());
  await screen.findByTestId("tasks-page");
  expect(document.querySelector(".fi-dialog-overlay")).toBeNull();
  expect(document.body.style.pointerEvents).not.toBe("none");
  expect(video.closest('[data-pip-outlet="background"]')).toHaveAttribute("inert");
  await user.click(screen.getByRole("button", { name: /^返回播放页面/ }));
  await waitFor(() => expect(link()).toHaveFocus());
  await user.keyboard("{Escape}");
  expect(screen.getByLabelText("录像播放器")).toBe(video);
});

it.each([403, 404])("后台播放失去回放索引（%s）时移除浮条和隐藏播放器", async (status) => {
  let denied = false;
  server.use(
    http.get(directory + "/" + session.id, () =>
      HttpResponse.json({ ...session, session_state: "CLOSED", ended_at: session.detected_at }),
    ),
    http.get(content + "/transcript", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(directory + "/" + session.id + "/playback", () =>
      denied
        ? HttpResponse.json({}, { status })
        : HttpResponse.json({
            session_id: session.id,
            items: [{ kind: "VIDEO", segment_id: "a", start_ms: 0, end_ms: 30000 }],
          }),
    ),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  const user = userEvent.setup();
  render(<App />);
  const video = await screen.findByLabelText("录像播放器");
  const tab = screen.getByRole("tab", { selected: true });
  fireEvent.contextMenu(tab);
  await user.click(screen.getByRole("menuitem", { name: "标签静音" }));
  await waitFor(() => expect(video).toHaveProperty("muted", true));
  await user.click(screen.getByRole("button", { name: "更多播放选项" }));
  await user.click(screen.getByRole("button", { name: "允许后台播放" }));
  act(() => {
    window.history.pushState({}, "", "/contents");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  expect(await screen.findByRole("region", { name: "后台播放器" })).toBeVisible();
  expect(video.closest('[data-pip-outlet="background"]')).toHaveAttribute("inert");
  denied = true;
  const source = BrowserEventSource.instances.at(-1);
  if (!source) throw new Error("没有事件连接");
  act(() => {
    source.dispatchEvent(
      new MessageEvent("stream.reset", { data: JSON.stringify({ reason: "cursor_expired" }) }),
    );
  });
  await waitFor(() => expect(video).not.toBeInTheDocument());
  expect(screen.queryByRole("region", { name: "后台播放器" })).toBeNull();
  expect(window.location.pathname).toBe("/contents");
});

const reprocessPath = directory + "/" + session.id + "/reprocess";
const previewReceipt = {
  digest: "a".repeat(64),
  scope: "分片 #0",
  impact: "保留当前稿，生成候选版本。",
  cost: "按实际使用量结算。",
  task_id: null,
};
const redoTask = "8416a2f2-4ef7-47e8-95f3-455ffd9d8e9a";

async function renderReprocess(
  extra: Partial<ApiSchemas["LiveSession"]>,
  report?: ApiSchemas["LiveTranscriptSummary"],
  onDetail?: () => void,
) {
  server.use(
    http.get(directory + "/" + session.id, () => {
      onDetail?.();
      return HttpResponse.json({
        ...session,
        session_state: "CLOSED",
        ended_at: "2026-12-17T00:03:00Z",
        recording_state: "STOPPED",
        ai_state: "COMPLETED",
        ...extra,
      });
    }),
    http.get(content + "/transcript", () =>
      HttpResponse.json({
        items: [first, { ...first, id: "part-2", part_no: 2 }],
        next_cursor: null,
      }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
    http.get(content + "/live-summary", () =>
      report ? HttpResponse.json(report) : new HttpResponse(null, { status: 204 }),
    ),
    http.get(directory + "/" + session.id + "/playback", () =>
      HttpResponse.json({ session_id: session.id, items: [] }),
    ),
  );
  window.history.replaceState({}, "", "/live/" + session.id);
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole("button", { name: "AI 处理进度" });
  expect(screen.queryByRole("button", { name: "重新处理" })).toBeNull();
  return user;
}

it("长场详情带回终态计数，首次打开与重开均不追加请求", async () => {
  const count = vi.fn();
  const user = await renderReprocess(
    {
      ai_state: "SUCCESS",
      stage_health: [],
      processing: {
        duration_ms: 31000,
        audio_pieces: 1743,
        recognized: 1743,
        audio_ms: null,
        text_ms: null,
        corrected: null,
        text_pieces: null,
        proposals: null,
        accepted: null,
        proposal_samples: null,
        edit_samples: null,
        unchanged: null,
        layout_windows: null,
        layout_total: null,
        sentences: null,
        paragraphs: null,
        sentence_breaks: null,
        paragraph_breaks: null,
        topics: null,
        excerpts: null,
        latest_topic_ms: null,
        topic_windows: null,
        topic_waiting: null,
        topic_failed: null,
        asr_until_ms: null,
        correct_until_ms: null,
        layout_until_ms: null,
        topics_until_ms: null,
      },
    },
    undefined,
    count,
  );
  const button = screen.getByRole("button", { name: "AI 处理进度" });
  for (let i = 0; i < 2; i++) {
    await user.click(button);
    expect(await screen.findByLabelText("本场处理概况")).toBeVisible();
    await user.keyboard("{Escape}");
    expect(button).toHaveFocus();
  }
  expect(count).toHaveBeenCalledTimes(1);
});

it.each([
  ["SUCCESS", 1],
  ["RUNNING", 2],
  ["FAILED", 2],
] as const)("重开进度时仅复用新鲜的已完成明细 %s", async (ai_state, expected) => {
  const user = await renderReprocess({ ai_state });
  const requests: string[] = [];
  server.use(
    http.get(directory + "/" + session.id, ({ request }) => {
      requests.push(new URL(request.url).search);
      return HttpResponse.json({
        ...session,
        session_state: "CLOSED",
        ended_at: "2026-12-17T00:03:00Z",
        recording_state: "STOPPED",
        ai_state,
        stage_health: [],
        processing: { duration_ms: 31000, audio_pieces: 2, recognized: 2 },
      });
    }),
  );
  const button = screen.getByRole("button", { name: "AI 处理进度" });
  await user.click(button);
  await screen.findByLabelText("本场处理概况");
  await user.keyboard("{Escape}");
  await user.click(button);
  await screen.findByLabelText("本场处理概况");
  await waitFor(() => expect(requests).toEqual(Array(expected).fill("?include_processing=true")));
});

async function openReprocess(extra: Partial<ApiSchemas["LiveSession"]> = {}) {
  const user = await renderReprocess(extra);
  expect(screen.queryByRole("button", { name: "重新生成总结" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const dialog = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  await user.click(await dialog.findByRole("button", { name: "重新处理" }));
  expect(screen.queryByRole("radio", { name: "整场总结" })).toBeNull();
  return user;
}

it("处理进度与分片共用一个弹窗，返回保留位置和选择，关闭后清空", async () => {
  const user = await renderReprocess({});
  const open = screen.getByRole("button", { name: "AI 处理进度" });
  await user.click(open);
  const original = await screen.findByRole("dialog", { name: "AI 处理进度" });
  const body = original.querySelector('[data-dialog-section="body"]');
  if (!body) throw Error("缺少进度正文");
  body.scrollTop = 78;
  await user.click(within(original).getByRole("button", { name: "重新处理" }));
  expect(screen.getAllByRole("dialog", { hidden: true })).toEqual([original]);
  expect(document.querySelectorAll(".fi-dialog-overlay")).toHaveLength(1);
  await user.click(screen.getByRole("radio", { name: "分句分段" }));
  await user.type(screen.getByRole("searchbox", { name: "搜索分片" }), "第一");
  await user.click(await screen.findByRole("radio", { name: /#0/ }));
  await user.click(screen.getByRole("button", { name: "返回进度" }));
  expect(screen.getByRole("dialog", { name: "AI 处理进度" })).toBe(original);
  expect(original.querySelector('[data-dialog-section="body"]')?.scrollTop).toBe(78);
  const again = screen.getByRole("button", { name: "重新处理" });
  expect(again).toHaveFocus();
  await user.click(again);
  expect(screen.getByRole("searchbox", { name: "搜索分片" })).toHaveValue("第一");
  expect(screen.getByRole("radio", { name: "分句分段" })).toBeChecked();
  expect(screen.getByRole("radio", { name: /#0/ })).toBeChecked();
  await user.click(screen.getByRole("button", { name: "关闭" }));
  expect(screen.queryByRole("dialog", { hidden: true })).toBeNull();
  await user.click(open);
  await user.click(screen.getByRole("button", { name: "重新处理" }));
  expect(screen.getByRole("searchbox", { name: "搜索分片" })).toHaveValue("");
  expect(screen.getByRole("radio", { name: "音频转写" })).toBeChecked();
  expect(screen.getByRole("button", { name: "预览影响和费用" })).toBeDisabled();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog", { hidden: true })).toBeNull();
});

it("从直播业务页按时间选择原分片，先看影响与费用，明确确认后才创建关联任务", async () => {
  const calls: { body: unknown; key: string | null; csrf: string | null }[] = [];
  server.use(
    http.post(reprocessPath, async ({ request }) => {
      calls.push({
        body: await request.json(),
        key: request.headers.get("Idempotency-Key"),
        csrf: request.headers.get("X-CSRF-Token"),
      });
      return HttpResponse.json({
        ...previewReceipt,
        task_id: calls.length === 1 ? null : redoTask,
      });
    }),
  );
  const user = await openReprocess();
  expect(screen.getByRole("radio", { name: "音频转写" })).toBeChecked();
  const preview = screen.getByRole("button", { name: "预览影响和费用" });
  expect(preview).toBeDisabled();
  expect(calls).toHaveLength(0);
  expect(await screen.findAllByRole("radio", { name: /#0/ })).toHaveLength(1);
  await user.click(screen.getByRole("radio", { name: /第一段已加载/ }));
  await user.click(preview);
  expect(await screen.findByText(previewReceipt.impact)).toBeVisible();
  expect(screen.getByText(previewReceipt.cost)).toBeVisible();
  expect(calls).toHaveLength(1);
  expect(calls[0]).toMatchObject({ body: { stage: "asr", sequence: 0 }, csrf: "test-csrf-token" });
  expect(calls[0]?.key).toMatch(/.+/);
  expect(calls[0]?.key).not.toBe(previewReceipt.digest);
  await user.click(screen.getByRole("button", { name: "确认并提交" }));
  expect(await screen.findByRole("link", { name: "查看任务" })).toHaveAttribute(
    "href",
    "/tasks/" + redoTask + "?from=live&live_session_id=" + session.id,
  );
  expect(calls).toHaveLength(2);
  expect(calls[1]).toEqual({
    body: { stage: "asr", sequence: 0, confirm: previewReceipt.digest },
    csrf: "test-csrf-token",
    key: previewReceipt.digest,
  });
});

it("按关键词查找后页校对稿，切换处理阶段和修改范围仍保留所选分片", async () => {
  const user = await renderReprocess({});
  const body = vi.fn();
  server.use(
    http.get(content + "/transcript", ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (params.get("part_no") !== "1")
        return HttpResponse.json({ items: [first], next_cursor: null });
      return HttpResponse.json(
        params.get("cursor")
          ? {
              items: [
                {
                  ...first,
                  id: "later",
                  sequence_no: 101,
                  start_ms: 3600000,
                  end_ms: 3630000,
                  text: "这里有关键语句。",
                },
              ],
              next_cursor: null,
            }
          : { items: [first], next_cursor: first.id },
      );
    }),
    http.post(reprocessPath, async ({ request }) => {
      body(await request.json());
      return HttpResponse.json({ ...previewReceipt, scope: "分片 100～109" });
    }),
  );
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  await user.click(await screen.findByRole("button", { name: "重新处理" }));
  const input = await screen.findByRole("searchbox", { name: "搜索分片" });
  await user.type(input, "关键");
  await user.click(await screen.findByRole("radio", { name: /#101/ }));
  await user.click(screen.getByRole("radio", { name: "智能校对" }));
  expect(screen.getByRole("radio", { name: /#101/ })).toBeChecked();
  await user.click(screen.getByRole("radio", { name: "分句分段" }));
  await user.click(screen.getByRole("button", { name: "预览影响和费用" }));
  expect(await screen.findByText("分片 100～109")).toBeVisible();
  expect(screen.getByText(/所选分片 #101/)).toHaveTextContent("01:00:00");
  expect(body).toHaveBeenCalledExactlyOnceWith({ stage: "reading", sequence: 101 });
  await user.click(screen.getByRole("button", { name: "修改范围" }));
  expect(screen.getByRole("searchbox", { name: "搜索分片" })).toHaveValue("关键");
  expect(screen.getByRole("radio", { name: /#101/ })).toBeChecked();
  await user.click(screen.getByRole("button", { name: "清空搜索" }));
  expect(screen.getByRole("button", { name: "预览影响和费用" })).toBeDisabled();
});

it("用原始时间直接查到跨小时片段，排除相邻边界、原稿和不可校对分片", async () => {
  const user = await renderReprocess({});
  const ranges = vi.fn();
  server.use(
    http.get(content + "/transcript", ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (params.has("from_ms"))
        ranges(params.get("from_ms"), params.get("to_ms"), params.get("part_no"));
      return HttpResponse.json({
        items: [
          { ...first, end_ms: 3600000 },
          {
            ...first,
            id: "no-proof",
            text: "不可显示的原稿",
            corrected_version_id: null,
            sequence_no: 88,
            start_ms: 3600000,
            end_ms: 3630000,
          },
        ],
        next_cursor: null,
      });
    }),
  );
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  await user.click(await screen.findByRole("button", { name: "重新处理" }));
  await user.type(await screen.findByRole("searchbox", { name: "搜索分片" }), "01:00:00");
  await waitFor(() => expect(ranges).toHaveBeenCalledWith("3600000", "3600001", "1"));
  await user.click(await screen.findByRole("radio", { name: /#88/ }));
  expect(screen.queryByRole("radio", { name: /#0/ })).toBeNull();
  expect(screen.queryByText("不可显示的原稿")).toBeNull();
  await user.click(screen.getByRole("radio", { name: "智能校对" }));
  expect(screen.getByRole("radio", { name: /#88/ })).toBeDisabled();
  expect(screen.getByRole("button", { name: "预览影响和费用" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "清空搜索" }));
  await user.type(screen.getByRole("searchbox", { name: "搜索分片" }), "#0");
  await user.click(await screen.findByRole("radio", { name: /#0/ }));
  expect(screen.getByRole("button", { name: "预览影响和费用" })).toBeEnabled();
});

it("待核验媒体不开放预览或确认", async () => {
  await openReprocess({ recording_validation_state: "PENDING" });
  expect(screen.getByText(/录像仍在核验/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "预览影响和费用" })).toBeNull();
});

it.each([409, 503, 200])(
  "提交整场重建返回 %i 时不重发，失效需重新预览，回执不明查任务",
  async (status) => {
    const bodies: unknown[] = [];
    server.use(
      http.post(reprocessPath, async ({ request }) => {
        bodies.push(await request.json());
        if (bodies.length === 1)
          return HttpResponse.json({
            ...previewReceipt,
            scope: "整场",
            cost: "本地重建，不调用模型。",
          });
        if (status === 200)
          return HttpResponse.json({
            ...previewReceipt,
            task_id: redoTask,
            digest: "b".repeat(64),
          });
        return HttpResponse.json(
          {
            type: "about:blank",
            title: "预览已过期",
            code: "RERUN_NOT_ALLOWED",
            request_id: "redo",
            status,
            retryable: false,
          },
          { status },
        );
      }),
    );
    const user = await openReprocess();
    await user.click(screen.getByRole("radio", { name: "重建时间轴" }));
    await user.click(screen.getByRole("button", { name: "预览影响和费用" }));
    await user.click(await screen.findByRole("button", { name: "确认重建" }));
    if (status === 409) {
      expect(await screen.findByText(/请重新预览后再确认/)).toBeVisible();
      expect(screen.getByRole("button", { name: "预览影响和费用" })).toBeEnabled();
    } else {
      expect(await screen.findByText(/提交结果尚未核实/)).toBeVisible();
      expect(screen.getByRole("link", { name: "查看本场任务" })).toHaveAttribute(
        "href",
        "/tasks?live_session_id=" + session.id,
      );
      expect(screen.queryByRole("button", { name: "预览影响和费用" })).toBeNull();
    }
    expect(screen.queryByRole("button", { name: "确认重建" })).toBeNull();
    expect(bodies).toEqual([
      { stage: "timeline" },
      { stage: "timeline", confirm: previewReceipt.digest },
    ]);
  },
);

const originState = {
  taskSession: session.id,
  taskOriginId: taskFixture.id,
  taskStart: 0,
  taskSequence: 0,
  livePanel: "逐字稿",
};
const originTask = {
  ...taskFixture,
  kind: "live_segment.asr",
  state: "SUCCESS",
  content_id: session.content_id,
  context: { live_session_id: session.id, playback_start_ms: 0, sequence: 0 },
  result_version_ids: [first.raw_version_id],
};
const originEndpoint = "*/api/v1/tasks/" + taskFixture.id;

function openTaskResult(state: object = originState, segment = first, live = session) {
  server.use(
    http.get(directory + "/" + session.id, () => HttpResponse.json(live)),
    http.get(directory + "/" + session.id + "/playback", () =>
      HttpResponse.json({ session_id: session.id, items: [] }),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [segment], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({ usr: state }, "", "/live/" + session.id);
  render(<App />);
}

it.each([
  ["live_segment.asr", first.raw_version_id, "原始转写版本一致，逐字稿显示当前校对稿。"],
  ["live_segment.correct", first.anchor_id, "当前校对版本与任务结果一致。"],
  ["transcript.reading_layout", first.id, "当前分段版本与任务结果一致。"],
  ["live_segment.correct", first.raw_version_id, "当前校对版本与任务结果不同，请以任务详情为准。"],
  ["transcript.reading_layout", first.anchor_id, "当前分段版本与任务结果不同，请以任务详情为准。"],
])("任务定位按实际分片的对应字段核对 %s · %s", async (kind, id, message) => {
  server.use(
    http.get(originEndpoint, () =>
      HttpResponse.json({ ...originTask, kind, result_version_ids: [id] }),
    ),
  );
  openTaskResult(originState, {
    ...first,
    corrected_version_id: first.anchor_id,
    reading_breaks: {
      layout_version_id: first.id,
      paragraph_ends: [],
      sentence_ends: [],
      simulated: false,
    },
  });
  expect(await screen.findByText(message, {}, { timeout: 5000 })).toBeVisible();
  expect(screen.getByRole("link", { name: "返回任务详情" })).toHaveAttribute(
    "href",
    "/tasks/" + taskFixture.id + "?from=live&live_session_id=" + session.id,
  );
  expect(location.search).toBe("");
});

it("来源任务稍后通过核验时，按任务和场次返回原详情；同一标题没有参与版本判断", async () => {
  let done!: () => void;
  const gate = new Promise<void>((resolve) => {
    done = resolve;
  });
  server.use(
    http.get(originEndpoint, async () => {
      await gate;
      return HttpResponse.json({
        ...originTask,
        kind: "live.topics",
        result_version_ids: [timeline.version_id],
      });
    }),
    http.get(originEndpoint + "/attempts", () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
  );
  openTaskResult({ ...originState, livePanel: "时间轴" });
  try {
    expect(await screen.findByText(first.text)).toBeVisible();
    expect(screen.queryByRole("link", { name: "返回任务详情" })).toBeNull();
  } finally {
    done();
  }
  expect(await screen.findByText("当前时间轴版本与任务结果一致。")).toBeVisible();
  expect(await screen.findByRole("button", { name: "时间轴", pressed: true })).toBeVisible();
  await userEvent.click(screen.getByRole("link", { name: "返回任务详情" }));
  expect(await screen.findByTestId("task-detail-page")).toBeVisible();
  expect(location.pathname).toBe("/tasks/" + taskFixture.id);
});

it("时间轴版本已经变化时明确提示，缺少版本时不按起点推断", async () => {
  let ids = [first.id];
  server.use(
    http.get(originEndpoint, () =>
      HttpResponse.json({ ...originTask, kind: "live.topics", result_version_ids: ids }),
    ),
  );
  openTaskResult({ ...originState, livePanel: "时间轴" });
  expect(await screen.findByText("当前时间轴版本与任务结果不同，请以任务详情为准。")).toBeVisible();
  ids = [];
  const source = BrowserEventSource.instances.at(-1);
  if (!source) throw Error("没有事件连接");
  act(() => {
    source.dispatchEvent(
      new MessageEvent("stream.reset", { data: JSON.stringify({ reason: "cursor_expired" }) }),
    );
  });
  expect(await screen.findByText("任务缺少可核对的结果版本，请以任务详情为准。")).toBeVisible();
});

const publishedReport: ApiSchemas["LiveTranscriptSummary"] = {
  session_id: session.id,
  content_id: session.content_id,
  task_id: taskFixture.id,
  version: "c".repeat(64),
  title: "整场复盘",
  brief: { heading: "开场", text: "内容", anchor_ids: [] },
  sections: [],
  citations: [],
  partial: false,
  simulated: false,
  gaps: [],
  limitations: [],
  transcribed_bps: 10000,
};

const closedWithProgress: ApiSchemas["LiveSession"] = {
  ...session,
  ai_state: "SUCCESS",
  platform_state: "OFFLINE",
  session_state: "CLOSED",
  ended_at: "2026-12-17T01:00:00Z",
  analysis_progress: {
    audio_bps: 9747,
    transcript_bps: 8062,
    correction_bps: 8062,
    timeline_bps: 8000,
    summary_state: "PARTIAL",
    summary_message: "部分分章使用本地摘录。",
    task_id: taskFixture.id,
  },
};

it("已发布同场总结首读只查一次详情，新的报告版本重新核验", async () => {
  const invalidate = vi.spyOn(QueryClient.prototype, "invalidateQueries");
  const read = vi.fn();
  const user = await renderReprocess(closedWithProgress, publishedReport, read);
  await user.click(await screen.findByRole("button", { name: "总结" }));
  await screen.findByRole("button", { name: "重新生成总结" });
  expect(read).toHaveBeenCalledTimes(1);
  expect(invalidate).not.toHaveBeenCalledWith({ queryKey: ["live", "detail", session.id] });
  server.use(
    http.get(content + "/live-summary", () =>
      HttpResponse.json({ ...publishedReport, version: "d".repeat(64) }),
    ),
  );
  const source = BrowserEventSource.instances.at(-1);
  if (!source) throw new Error("没有事件连接");
  act(() => {
    source.dispatchEvent(
      new MessageEvent("stream.reset", { data: JSON.stringify({ reason: "cursor_expired" }) }),
    );
  });
  await waitFor(() =>
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["live", "detail", session.id] }),
  );
});

it("只从总结页重新生成，打开仅预览一次，取消不提交，确认绑定本次摘要", async () => {
  const bodies: unknown[] = [];
  server.use(
    http.post(reprocessPath, async ({ request }) => {
      const body = await request.json();
      bodies.push(body);
      return HttpResponse.json({
        ...previewReceipt,
        scope: "整场",
        task_id: bodies.length === 3 ? redoTask : null,
      });
    }),
  );
  const user = await renderReprocess(closedWithProgress, publishedReport);
  await user.click(await screen.findByRole("button", { name: "总结" }));
  const trigger = await screen.findByRole("button", { name: "重新生成总结" });
  expect(bodies).toEqual([]);
  await user.click(trigger);
  expect(await screen.findByText(previewReceipt.cost)).toBeVisible();
  expect(screen.queryByLabelText("处理阶段")).toBeNull();
  expect(screen.queryByText("修改范围")).toBeNull();
  await user.click(screen.getByRole("button", { name: "取消" }));
  expect(bodies).toEqual([{ stage: "summary" }]);
  await user.click(trigger);
  await user.click(await screen.findByRole("button", { name: "确认重新生成" }));
  expect(await screen.findByText(/已受理「整场总结」/)).toBeVisible();
  expect(bodies).toEqual([
    { stage: "summary" },
    { stage: "summary" },
    { stage: "summary", confirm: previewReceipt.digest },
  ]);
});

it.each(["模拟报告", "发布任务不同步", "等待重试"])("%s 时不开放手动生成", async (reason) => {
  const progress = closedWithProgress.analysis_progress;
  if (!progress) throw Error("缺少进度");
  const user = await renderReprocess(
    {
      ...closedWithProgress,
      analysis_progress:
        reason === "等待重试"
          ? { ...progress, summary_state: "WAITING", summary_wait_reason: "RETRY" }
          : progress,
    },
    {
      ...publishedReport,
      simulated: reason === "模拟报告",
      task_id: reason === "发布任务不同步" ? first.id : taskFixture.id,
    },
  );
  await user.click(await screen.findByRole("button", { name: "总结" }));
  await screen.findByText("整场复盘");
  expect(screen.queryByRole("button", { name: "重新生成总结" })).toBeNull();
  if (reason === "等待重试") {
    await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
    const dialog = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
    expect(dialog.queryByRole("button", { name: "重新处理" })).toBeNull();
  }
});

it.each([
  [publishedReport, "已完成", "部分分章使用本地摘录。"],
  [
    { ...publishedReport, brief: { ...publishedReport.brief, text: "" } },
    "待核对",
    "报告中暂未读到可展示的总结正文。",
  ],
  [{ ...publishedReport, simulated: true }, "待核对", "模拟总结不能确认正式交付。"],
  [null, "待核对", "暂未读到已发布的下播整场总结。"],
  [
    { ...publishedReport, task_id: first.id },
    "待核对",
    "本场总结发布记录尚未同步，暂时无法核对发布任务。",
  ],
  [{ ...publishedReport, session_id: first.id }, "待核对", "总结与当前场次不匹配。"],
] as const)("分章仅导航本场总结，进度与正式报告交叉核对 %s", async (report, label, message) => {
  const taskRead = vi.fn();
  server.use(
    http.get(originEndpoint, () => {
      taskRead();
      return HttpResponse.json(originTask);
    }),
    http.get(content + "/live-summary", () =>
      report ? HttpResponse.json(report) : new HttpResponse(null, { status: 204 }),
    ),
  );
  openTaskResult({ taskSession: session.id, livePanel: "总结" }, first, closedWithProgress);
  expect(await screen.findByRole("button", { name: "总结", pressed: true })).toBeVisible();
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "总结", pressed: true })).toHaveAttribute(
      "aria-description",
      label,
    ),
  );
  expect(screen.queryByLabelText("来源任务")).toBeNull();
  expect(screen.queryByText(/当前总结由这项任务发布|任务缺少可核对的结果版本/)).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const dialog = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  expect(await dialog.findByText(message)).toBeVisible();
  expect(dialog.getByText(label)).toBeVisible();
  if (label !== "已完成") expect(dialog.queryByText(/已完成/)).toBeNull();
  expect(taskRead).not.toHaveBeenCalled();
});

it("正式来源任务与当前报告一致，但进度指向另一轮发布时不能确认交付", async () => {
  server.use(
    http.get(originEndpoint, () =>
      HttpResponse.json({
        ...originTask,
        kind: "live.summary",
        context: {
          live_session_id: session.id,
          result_detail: { title: "正式版", version_id: first.raw_version_id },
        },
      }),
    ),
    http.get(content + "/live-summary", () => HttpResponse.json(publishedReport)),
  );
  const progress = closedWithProgress.analysis_progress;
  if (!progress) throw Error("缺少进度");
  openTaskResult(
    { taskSession: session.id, taskOriginId: taskFixture.id, livePanel: "总结" },
    first,
    {
      ...closedWithProgress,
      analysis_progress: { ...progress, task_id: first.id },
    },
  );
  expect(await screen.findByText("本场总结发布记录尚未同步，暂时无法核对发布任务。")).toBeVisible();
  expect(screen.queryByText("当前总结由这项任务发布。")).toBeNull();
});

it.each([
  [taskFixture.id, "当前总结由这项任务发布。"],
  [first.id, "当前总结由其他任务发布，请返回任务详情查看原结果。"],
  [null, "无法核对当前总结的发布任务。"],
] as const)("总结使用发布任务核验，不比较正文摘要与版本编号 %s", async (task_id, message) => {
  server.use(
    http.get(originEndpoint, () =>
      HttpResponse.json({
        ...originTask,
        kind: "live.summary",
        context: {
          live_session_id: session.id,
          result_detail: { title: "发布时内容", version_id: first.raw_version_id },
        },
      }),
    ),
    http.get(content + "/live-summary", () => HttpResponse.json({ ...publishedReport, task_id })),
  );
  openTaskResult(
    { taskSession: session.id, taskOriginId: taskFixture.id, livePanel: "总结" },
    first,
    {
      ...session,
      ai_state: "SUCCESS",
      platform_state: "OFFLINE",
      session_state: "CLOSED",
      ended_at: "2026-12-17T01:00:00Z",
    },
  );
  expect(await screen.findByText(message)).toBeVisible();
  expect(await screen.findByRole("button", { name: "总结", pressed: true })).toBeVisible();
});

it.each([
  { taskOriginId: "not-an-id" },
  { taskSession: first.id },
  { taskSequence: -1 },
  { taskStart: "0" },
  { noticeSession: session.id },
])("任务来源参数无效时不读取任务，更不沿用定位 %j", async (bad) => {
  let calls = 0;
  server.use(
    http.get("*/api/v1/tasks/:id", () => {
      calls++;
      return HttpResponse.json(originTask);
    }),
  );
  openTaskResult({ ...originState, livePanel: "时间轴", ...bad });
  expect(await screen.findByText("任务来源无效，已打开本场直播。")).toBeVisible();
  expect(screen.queryByRole("link", { name: "返回任务详情" })).toBeNull();
  expect(screen.getByRole("button", { name: "逐字稿", pressed: true })).toBeVisible();
  expect(calls).toBe(0);
});

it.each([
  { id: first.id },
  { content_id: first.id },
  { context: { ...originTask.context, live_session_id: first.id } },
  { context: { ...originTask.context, playback_start_ms: 500 } },
  { context: { ...originTask.context, sequence: 5 } },
  { kind: "live.topics" },
])("来源任务实际响应和场次或定位不符时隐藏返回 %j", async (changes) => {
  server.use(http.get(originEndpoint, () => HttpResponse.json({ ...originTask, ...changes })));
  openTaskResult();
  expect(await screen.findByText("任务来源或定位信息与本场不符，未自动定位。")).toBeVisible();
  expect(screen.queryByRole("link", { name: "返回任务详情" })).toBeNull();
});

it.each([
  [403, "无权查看来源任务，已打开本场直播。"],
  [404, "来源任务已清理或不存在，已打开本场直播。"],
] as const)("任务权限或有效性变化后撤下旧返回和核验结论 %s", async (status, message) => {
  let revoked = false;
  server.use(
    http.get(originEndpoint, () =>
      revoked ? HttpResponse.json({}, { status }) : HttpResponse.json(originTask),
    ),
  );
  openTaskResult(originState, { ...first, corrected_version_id: null });
  const match = await screen.findByText("当前原始转写版本与任务结果一致。");
  revoked = true;
  const source = BrowserEventSource.instances.at(-1);
  if (!source) throw Error("没有事件连接");
  act(() => {
    source.dispatchEvent(
      new MessageEvent("stream.reset", { data: JSON.stringify({ reason: "cursor_expired" }) }),
    );
  });
  expect(await screen.findByText(message)).toBeVisible();
  expect(match).not.toHaveTextContent("版本与任务结果一致");
  expect(screen.queryByRole("link", { name: "返回任务详情" })).toBeNull();
});

it("同一任务详情仍在缓存时，等待再次核权才允许从直播返回任务", async () => {
  let revoked = false;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  server.use(
    http.get(originEndpoint, async () => {
      if (!revoked) return HttpResponse.json(originTask);
      await gate;
      return HttpResponse.json({}, { status: 403 });
    }),
    http.get(originEndpoint + "/attempts", () =>
      HttpResponse.json({ items: [], next_cursor: null }),
    ),
    detail,
    http.get(directory + "/" + session.id + "/playback", () =>
      HttpResponse.json({ session_id: session.id, items: [] }),
    ),
    http.get(content + "/transcript", () =>
      HttpResponse.json({ items: [first], next_cursor: null }),
    ),
    http.get(content + "/timeline", () => HttpResponse.json(timeline)),
  );
  window.history.replaceState({}, "", "/tasks/" + taskFixture.id);
  render(<App />);
  await screen.findByRole("link", { name: "定位分片" }, { timeout: 5000 });
  revoked = true;
  act(() => {
    window.history.pushState({ usr: originState, key: "from-detail" }, "", "/live/" + session.id);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  try {
    await screen.findByText(first.text);
    expect(screen.getByText("正在核对来源任务…")).toBeVisible();
    expect(screen.queryByRole("link", { name: "返回任务详情" })).toBeNull();
  } finally {
    release();
  }
  expect(await screen.findByText("无权查看来源任务，已打开本场直播。")).toBeVisible();
  expect(screen.queryByRole("link", { name: "返回任务详情" })).toBeNull();
});

it("暂时无法读取任务时可原地重试，当前分片没有校对版本时保留未知", async () => {
  let offline = true;
  server.use(
    http.get(originEndpoint, () =>
      offline
        ? HttpResponse.json({}, { status: 503 })
        : HttpResponse.json({ ...originTask, kind: "live_segment.correct" }),
    ),
  );
  openTaskResult(originState, { ...first, corrected_version_id: null });
  const retry = await screen.findByRole("button", { name: "重新核对" });
  expect(screen.queryByRole("link", { name: "返回任务详情" })).toBeNull();
  offline = false;
  await userEvent.click(retry);
  expect(await screen.findByText("无法核对当前校对版本，请以任务详情为准。")).toBeVisible();
  expect(screen.getByRole("link", { name: "返回任务详情" })).toBeVisible();
});

it("进度首开等待完整明细，不能闪现简版阶段结论", async () => {
  const user = await renderReprocess(closedWithProgress, publishedReport);
  let finish!: () => void;
  const wait = new Promise<void>((resolve) => {
    finish = resolve;
  });
  server.use(
    http.get(directory + "/" + session.id, async () => {
      await wait;
      return HttpResponse.json({
        ...closedWithProgress,
        stage_health: [],
        processing: { duration_ms: 31000, audio_pieces: 2, recognized: 2 },
      });
    }),
  );
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const dialog = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  try {
    expect(dialog.queryByText("本场阶段任务已结束")).toBeNull();
    expect(dialog.getByText("正在读取处理进度")).toBeVisible();
  } finally {
    finish();
  }
  expect(await dialog.findByLabelText("本场处理概况")).toBeVisible();
  expect(dialog.queryByText("正在读取处理进度")).toBeNull();
});

it("进度重查已发布但读取失败的总结，仍失败时可在原弹窗重读", async () => {
  let available = false;
  const read = vi.fn();
  server.use(
    http.get(content + "/live-summary", () => {
      read();
      return available
        ? HttpResponse.json(publishedReport)
        : HttpResponse.json({ detail: "读取失败" }, { status: 409 });
    }),
  );
  openTaskResult({ taskSession: session.id, livePanel: "总结" }, first, closedWithProgress);
  const summary = await screen.findByRole("button", { name: "总结", pressed: true });
  await waitFor(() => expect(summary).toHaveAttribute("aria-description", "读取失败"));
  const before = read.mock.calls.length;
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "AI 处理进度" }));
  const dialog = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  expect(await dialog.findByText("整场总结读取失败，暂时无法核对发布结果。")).toBeVisible();
  expect(read).toHaveBeenCalledTimes(before + 1);
  expect(dialog.queryByText("本场阶段任务已结束")).toBeNull();
  available = true;
  await user.click(dialog.getByRole("button", { name: "重新读取整场总结" }));
  expect(await dialog.findByText("本场阶段任务已结束")).toBeVisible();
  expect(dialog.queryByText("待核对")).toBeNull();
  expect(read).toHaveBeenCalledTimes(before + 2);
});
