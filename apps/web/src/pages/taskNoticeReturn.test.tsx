import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, expect, it } from "vitest";
import { App } from "../App";
import { taskLiveLink } from "./taskPresentation";
import type { Notice } from "../api/notifications";
import type { ApiSchemas } from "../api/client";
import { useLayoutStore } from "../stores/layoutStore";
import { taskFixture } from "../test/fixtures";
import { server } from "../test/server";

beforeAll(async () => {
  await import("./NotificationsPage");
  await import("./TasksPage");
  await import("./LivePage");
  await import("./SettingsPage");
});

const session = "00000000-0000-4000-8000-000000000222";
const content = "00000000-0000-4000-8000-000000000333";
const reservation = "00000000-0000-4000-8000-000000000444";
const kind = "live_segment.asr";
const api = "*/api/v1";
const at = "2026-12-28T00:00:00Z";
const taskPath = "/tasks/" + taskFixture.id;
const historyPath = "/tasks?live_session_id=" + session + "&kind=" + kind + "&metric=recovered";
const task = {
  ...taskFixture,
  kind,
  content_id: content,
  state: "FAILED",
  reason: "UNRECORDED_ASR_FAILURE",
  context: {
    live_session_id: session,
    scope: "分片 #0 · 历史失败，已恢复",
    content_title: "收盘回顾",
    creator_name: null,
    platform: "douyin",
    result_summary: null,
    simulated: false,
    bills: [],
  },
} satisfies ApiSchemas["Task"];
const notice: Notice = {
  id: "00000000-0000-4000-8000-000000000555",
  title: "处理记录更新",
  body: "请核对原记录。",
  target: "task",
  object_id: task.id,
  reason: "PIPELINE_TASK_FAILED",
  platform: "douyin",
  severity: "warning",
  created_at: at,
  last_seen_at: at,
  read_at: null,
  resolved_at: at,
  resolution: "已恢复",
  occurrences: 1,
  revision: 2,
};

async function openNotice(overrides: Partial<Notice> = {}) {
  const item = { ...notice, ...overrides };
  const filters: (string | null)[] = [];
  server.use(
    http.get(api + "/notifications", ({ request }) => {
      filters.push(new URL(request.url).searchParams.get("filter"));
      return HttpResponse.json({ items: [item], total: 1, next_cursor: null });
    }),
    http.get(api + "/notifications/" + item.id, () => HttpResponse.json(item)),
    http.get(api + taskPath + "/attempts", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
  );
  window.history.replaceState({}, "", "/notifications");
  render(<App />);
  const user = userEvent.setup();
  async function follow() {
    await user.click(await screen.findByRole("button", { name: item.title }));
    return within(await screen.findByRole("dialog", { name: "通知详情" }));
  }
  const dialog = await follow();
  expect(filters[0]).toBe("all");
  return { user, dialog, follow };
}

it.each([true, false])(
  "任务通知保留提醒时的等待条件，解除后不显示当前处理要求 %s",
  async (active) => {
    const { dialog } = await openNotice({
      reason: "PIPELINE_WAITING_DEPENDENCY",
      resolved_at: active ? null : at,
      resolution: active ? null : "已收到上游结果",
    });
    if (active) expect(dialog.getByText(/提醒时 · 前置任务完成后将继续执行/)).toBeVisible();
    else expect(dialog.queryByText(/提醒时/)).toBeNull();
  },
);
it("已结束直播通知从进度定位已恢复任务，不继承普通筛选，已恢复任务可返回本场", async () => {
  const stage = {
    kind,
    stage: "直播转写",
    pending: 0,
    running: 0,
    failures: 1,
    unrecovered_failures: 0,
    reconciling: 0,
    retries: 0,
    last_at: at,
    last_task_id: reservation,
    state: "SUCCESS",
    last_error: null,
    issues: [],
  };
  const closed = {
    id: session,
    creator_id: notice.id,
    content_id: content,
    platform: "douyin",
    platform_state: "OFFLINE",
    session_state: "CLOSED",
    recording_state: "NOT_RECORDED",
    ai_state: "UNKNOWN",
    started_at: null,
    ended_at: at,
    recorded_ms: 0,
    lag_ms: null,
    detected_at: at,
    revision: 1,
    stage_health: [stage],
  } satisfies ApiSchemas["LiveSession"];
  const requests: URLSearchParams[] = [];
  useLayoutStore.getState().setTaskStateFilter("active");
  useLayoutStore.getState().setTabValue("/tasks", "tasks.search", JSON.stringify("旧词"));
  server.use(
    http.get(api + "/live-sessions/" + session, () => HttpResponse.json(closed)),
    http.get(api + "/tasks", ({ request }) => {
      requests.push(new URL(request.url).searchParams);
      return HttpResponse.json({
        items: [task],
        total_count: 1,
        next_cursor: null,
        summary: { active: 0, waiting: 0, attention: 0, partial: 0, completed_today: 0 },
      });
    }),
    http.get(api + taskPath, () => HttpResponse.json(task)),
  );
  const { user, dialog } = await openNotice({
    target: "live",
    object_id: session,
    reason: "PIPELINE_TASK_MISSING",
  });
  await user.click(await dialog.findByRole("link", { name: "AI 处理进度" }));
  const progress = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  expect(location.pathname + location.search).toBe("/live/" + session);
  const link = progress.getByRole("link", { name: "已恢复 1 次" });
  expect(link).toHaveAttribute("href", historyPath);
  await user.click(link);
  const list = within(await screen.findByTestId("tasks-page"));
  const row = await list.findByRole("link", { name: /收盘回顾/ });
  expect(row).toHaveTextContent("已恢复");
  expect(row).toHaveAttribute("href", taskPath + "?from=live&live_session_id=" + session);
  expect(list.getByLabelText("搜索任务")).toHaveValue("");
  expect(requests.map((p) => Object.fromEntries(p))).toEqual([
    { live_session_id: session, kind, q: "直播已恢复", limit: "25", include_summary: "true" },
  ]);
  await user.click(row);
  const detail = within(await screen.findByTestId("task-detail-page"));
  expect(detail.getByText("已恢复")).toBeVisible();
  expect(detail.queryByText(/前往处理/)).toBeNull();
  // 返回时先显示缓存场次，让明细在弹窗首次绘制后才到达。
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  server.use(
    http.get(api + "/live-sessions/" + session, async ({ request }) => {
      if (new URL(request.url).searchParams.has("include_processing")) await pending;
      return HttpResponse.json(closed);
    }),
  );
  await user.click(detail.getByRole("link", { name: "返回直播" }));
  await screen.findByLabelText("复制场次编号");
  expect(location.pathname + location.search).toBe("/live/" + session);
  expect(screen.getByText("已结束")).toBeVisible();
  const returned = within(await screen.findByRole("dialog", { name: "AI 处理进度" }));
  try {
    expect(await returned.findByText("正在读取处理进度")).toBeVisible();
    await new Promise(requestAnimationFrame);
    expect(returned.queryByRole("link", { name: "已恢复 1 次" })).toBeNull();
  } finally {
    release();
  }
  await waitFor(() => expect(returned.getByRole("link", { name: "已恢复 1 次" })).toHaveFocus());
});

it("任务通知重复进入时重新核实记录，过期后不沿用旧任务与直播跳转", async () => {
  let expired = false;
  server.use(
    http.get(api + taskPath, () =>
      expired
        ? HttpResponse.json(
            {
              title: "不存在",
              status: 404,
              code: "NOT_FOUND",
              request_id: "gone",
              retryable: false,
            },
            { status: 404 },
          )
        : HttpResponse.json(task),
    ),
  );
  const { user, dialog, follow } = await openNotice();
  await user.click(await dialog.findByRole("link", { name: "任务详情" }));
  await screen.findByTestId("task-detail-page");
  expect(location.pathname + location.search).toBe(taskPath);
  expect(screen.queryByRole("link", { name: "返回直播" })).toBeNull();
  expired = true;
  await user.click(screen.getByRole("tab", { name: "通知中心" }));
  const reopened = await follow();
  await user.click(await reopened.findByRole("link", { name: "任务详情" }));
  await screen.findByText("找不到这条任务");
  expect(screen.queryByText("收盘回顾")).toBeNull();
  expect(screen.queryByTitle("打开对应直播详情")).toBeNull();
});

it("任务通知收到其他任务的结果时不显示其正文、费用或直播入口", async () => {
  let unrelated = 0;
  server.use(
    http.get(api + taskPath, () => HttpResponse.json({ ...task, id: reservation })),
    http.get(api + "/tasks/" + reservation + "/attempts", () => {
      unrelated++;
      return HttpResponse.json({ items: [], total_count: 0, next_cursor: null });
    }),
  );
  const { user, dialog } = await openNotice();
  await user.click(await dialog.findByRole("link", { name: "任务详情" }));
  await screen.findByText("任务详情加载失败");
  expect(screen.queryByTestId("task-detail-page")).toBeNull();
  expect(unrelated).toBe(0);
  expect(screen.queryByText("收盘回顾")).toBeNull();
});

it.each([true, false])(
  "费用通知按单笔预留或旧任务核账，返回原任务不借用其他直播来源，带预留=%s",
  async (hasReservation) => {
    const queries: URLSearchParams[] = [];
    const id = hasReservation ? reservation : task.id;
    const field = hasReservation ? "reservation" : "task";
    const label = hasReservation ? "查看该笔预留" : "查看该任务费用";
    useLayoutStore.getState().openTab({
      path: "/tasks/" + notice.id + "?from=live&live_session_id=" + session,
      title: "其他任务",
    });
    server.use(
      http.get(api + "/tasks/" + notice.id, () => HttpResponse.json({ ...task, id: notice.id })),
      http.get(api + "/external-services/usage", ({ request }) => {
        queries.push(new URL(request.url).searchParams);
        return HttpResponse.json({
          items: [
            {
              reservation_id: reservation,
              task_id: task.id,
              task_kind: kind,
              content_title: "收盘回顾",
              provider: "deepseek",
              model_id: "deepseek-tools-asr",
              state: "settled",
              currency: "CNY",
              actual_amount: "0.01",
              estimated_amount: "0.01",
              created_at: at,
            },
          ],
          total_count: 1,
          next_cursor: null,
        });
      }),
      http.get(api + taskPath, () => HttpResponse.json(task)),
    );
    const { user, dialog } = await openNotice({
      target: "billing",
      reason: "BILLING_UNKNOWN",
      reservation_id: hasReservation ? reservation : null,
    });
    await user.click(await dialog.findByRole("link", { name: label }));
    const records = within(await screen.findByRole("table", { name: "调用记录" }));
    expect(location.pathname + location.search).toBe("/settings/billing?" + field + "=" + id);
    expect(queries.map((p) => Object.fromEntries(p))).toEqual([
      { limit: "10", q: id, [hasReservation ? "reservation_id" : "task_id"]: id },
    ]);
    const back = records.getByRole("link", { name: /收盘回顾/ });
    expect(back).toHaveAttribute("href", taskPath);
    await user.click(back);
    const detail = within(await screen.findByTestId("task-detail-page"));
    expect(detail.getByText("已恢复")).toBeVisible();
    expect(detail.queryByRole("link", { name: "返回直播" })).toBeNull();
    expect(detail.getByTitle("打开对应直播详情")).toHaveAttribute("href", "/live/" + session);
    const returnBill = detail.getByRole("link", { name: "返回账单" });
    expect(returnBill).toHaveAttribute("href", "/settings/billing?" + field + "=" + id);
    await user.click(returnBill);
    const restored = within(await screen.findByRole("table", { name: "调用记录" }));
    await waitFor(() => expect(restored.getByRole("link", { name: /收盘回顾/ })).toHaveFocus());
  },
);

it.each([true, false])(
  "总结通知不把多版本结果认作唯一发布，只有确切关联才给同场入口，关联=%s",
  async (associated) => {
    const summary = {
      ...task,
      kind: "live.summary",
      state: "SUCCESS",
      reason: null,
      result_version_ids: [reservation, notice.id],
      context: {
        ...task.context,
        scope: "整场",
        live_session_id: associated ? session : null,
        result_detail: {
          title: "报告内容",
          version_id: reservation,
          brief: "摘要",
          sections: [],
          text: "摘要",
          edits: null,
          source_text: null,
        },
      },
    } satisfies ApiSchemas["Task"];
    const report = {
      content_id: content,
      session_id: session,
      task_id: task.id,
      version: "f".repeat(64),
      title: "正式总结",
      brief: { heading: "概览", text: "可读报告", anchor_ids: [] },
      sections: [],
      citations: [],
      gaps: [],
      limitations: [],
      transcribed_bps: null,
      partial: false,
      simulated: false,
    } satisfies ApiSchemas["LiveTranscriptSummary"];
    expect(taskLiveLink(summary, report)).toBeNull();
    let reads = 0;
    server.use(
      http.get(api + taskPath, () => HttpResponse.json(summary)),
      http.get(api + "/contents/" + content + "/live-summary", () => {
        reads++;
        return HttpResponse.json(report);
      }),
    );
    const { user, dialog } = await openNotice();
    await user.click(await dialog.findByRole("link", { name: "任务详情" }));
    const detail = within(await screen.findByTestId("task-detail-page"));
    await waitFor(() => expect(reads).toBe(associated ? 1 : 0));
    expect(detail.queryByRole("link", { name: "查看整场总结" })).toBeNull();
    if (associated)
      expect(detail.getByTitle("打开对应直播详情")).toHaveAttribute("href", "/live/" + session);
    else expect(detail.queryByTitle("打开对应直播详情")).toBeNull();
  },
);

it("通知中的大写任务 UUID 与接口规范化的小写编号匹配", async () => {
  const id = "abcdef01-0000-4000-8000-000000000666";
  server.use(
    http.get(api + "/tasks/" + id.toUpperCase(), () => HttpResponse.json({ ...task, id })),
    http.get(api + "/tasks/" + id + "/attempts", () =>
      HttpResponse.json({ items: [], total_count: 0, next_cursor: null }),
    ),
  );
  const { user, dialog } = await openNotice({ object_id: id.toUpperCase() });
  await user.click(await dialog.findByRole("link", { name: "任务详情" }));
  const detail = within(await screen.findByTestId("task-detail-page"));
  expect(detail.getByText("已恢复")).toBeVisible();
});
