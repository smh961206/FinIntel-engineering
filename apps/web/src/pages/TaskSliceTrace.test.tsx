import { render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, expect, it } from "vitest";
import { App } from "../App";
import type { ApiSchemas } from "../api/client";
import { server } from "../test/server";
import { taskFixture } from "../test/fixtures";
import { canTraceSlice, sliceReturn } from "./taskSliceNavigation";
import { liveTaskHref } from "./taskPresentation";

beforeAll(async () => {
  await import("./TasksPage");
});
const id = taskFixture.id;
const session = "00000000-0000-4000-8000-000000000222";
const next = "00000000-0000-4000-8000-000000000333";
const version = "00000000-0000-4000-8000-000000000444";
const scope = { source_task_id: id, live_session_id: session, part_no: 1, sequence: 0 };
const url = "*/api/v1/tasks/:id";
const rows: ApiSchemas["TaskSliceItem"][] = [
  {
    id,
    kind: "live_segment.asr",
    stage: "live_segment.asr",
    state: "SUCCESS",
    match: "segment",
    versions: [{ id: version, revision: 1, role: "output", kind: "raw_asr" }],
  },
  {
    id: next,
    kind: "live.analysis",
    stage: "live.topics",
    state: "QUEUED",
    match: "citation",
    versions: [{ id: version, revision: 1, role: "citation", kind: "raw_asr" }],
  },
];
const page = { slice_scope: scope, items: rows, total_count: 2, next_cursor: null };

function setup(respond: (cursor: string | null) => Response = () => HttpResponse.json(page)) {
  const reads: string[] = [];
  const user = userEvent.setup();
  server.use(
    http.get(url, ({ params }) =>
      HttpResponse.json({
        ...taskFixture,
        id: params.id,
        kind: params.id === id ? "live_segment.asr" : "live.analysis",
        stage: params.id === id ? "live_segment.asr" : "live.topics",
        context: {
          live_session_id: session,
          sequence: params.id === id ? 0 : null,
          content_title: "合成场次",
          scope: "片段",
          bills: [],
        },
      }),
    ),
    http.get(url + "/attempts", () =>
      HttpResponse.json({ items: [], next_cursor: null, total_count: 0 }),
    ),
    http.get(url + "/trace", ({ request }) => {
      const section = new URL(request.url).searchParams.get("section");
      if (section === "slice") {
        reads.push(section);
        return respond(new URL(request.url).searchParams.get("cursor"));
      }
      return HttpResponse.json({ items: [], next_cursor: null, total_count: 0 });
    }),
  );
  window.history.replaceState({}, "", liveTaskHref(id, session));
  render(<App />);
  return { user, reads };
}

it("同片追溯按需展开，从其他阶段返回分片零和原直播入口", async () => {
  const { user, reads } = setup();
  await user.click(await screen.findByRole("button", { name: "更多详情" }));
  const drawer = within(await screen.findByRole("dialog", { name: "更多详情" }));
  expect(reads).toHaveLength(0);
  await user.click(drawer.getByRole("button", { name: "同片追溯" }));
  expect(await drawer.findByText("第 1 段 · 分片 #0 · 共 2 个任务")).toBeVisible();
  expect(drawer.getByText("产出原稿 V1")).toBeVisible();
  expect(drawer.getByText("引用原稿 V1")).toBeVisible();
  await user.click(drawer.getByRole("link", { name: /实时主题时间轴/ }));
  const back = await screen.findByRole("link", { name: "返回分片 #0" });
  expect(back).toHaveAttribute("href", liveTaskHref(id, session));
  await user.click(back);
  expect(await screen.findByRole("list", { name: "同片任务" })).toBeVisible();
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByRole("link", { name: "返回直播" })).toHaveAttribute(
    "href",
    "/live/" + session,
  );
});

it("同片翻页失败保留前页，重试同一游标并能返回首屏", async () => {
  const cursors: (string | null)[] = [];
  const first = [
    rows[0],
    ...Array.from({ length: 9 }, (_, i) => ({
      ...rows[1],
      id: next.slice(0, -2) + "5" + String(i),
    })),
  ];
  const { user } = setup((cursor) => {
    cursors.push(cursor);
    if (!cursor)
      return HttpResponse.json({ ...page, items: first, total_count: 11, next_cursor: "more" });
    if (cursors.length === 2) return HttpResponse.error();
    return HttpResponse.json({ ...page, items: rows.slice(1), total_count: 11 });
  });
  await user.click(await screen.findByRole("button", { name: "同片追溯" }));
  await user.click(await screen.findByRole("button", { name: "下一页" }));
  expect(await screen.findByText("下一页加载失败")).toBeVisible();
  expect(screen.getByText("产出原稿 V1")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "重试加载" }));
  await waitFor(() => expect(screen.queryByText("产出原稿 V1")).toBeNull());
  expect(screen.getByRole("link", { name: /实时主题时间轴/ })).toHaveAttribute(
    "href",
    "/tasks/" + next,
  );
  await user.click(screen.getByRole("button", { name: "上一页" }));
  expect(await screen.findByText("产出原稿 V1")).toBeVisible();
  expect(cursors).toEqual([null, "more", "more"]);
});

it("来源错场停止展示并可就地重试", async () => {
  let valid = false;
  const { user } = setup(() =>
    HttpResponse.json(valid ? page : { ...page, slice_scope: { ...scope, live_session_id: next } }),
  );
  await user.click(await screen.findByRole("button", { name: "同片追溯" }));
  expect(await screen.findByText("同片追溯读取失败")).toBeVisible();
  expect(screen.queryByRole("list", { name: "同片任务" })).toBeNull();
  valid = true;
  await user.click(screen.getByRole("button", { name: "重试同片追溯" }));
  expect(await screen.findByRole("list", { name: "同片任务" })).toBeVisible();
});

it("分段窗口起点、评测任务和缺失分片不冒充单片，拒绝错场返回", () => {
  const context = {
    ...taskFixture.context,
    live_session_id: session,
    sequence: 0,
    bills: [],
    content_title: null,
    creator_name: null,
    platform: null,
    scope: null,
    result_summary: null,
    result_preview: null,
    result_detail: null,
    simulated: false,
  };
  const task = { ...taskFixture, kind: "live_segment.correct", context };
  expect(canTraceSlice(task)).toBe(true);
  for (const kind of ["prompt.test.correction", "live.summary", "transcript.reading_layout"])
    expect(canTraceSlice({ ...task, kind })).toBe(false);
  expect(canTraceSlice({ ...task, context: { ...context, sequence: null } })).toBe(false);
  const origin = { session, source: next, target: id, sequence: 0 };
  for (const wrong of [
    { target: next },
    { source: "/settings" },
    { sequence: 1 },
    { session: next },
  ]) {
    expect(sliceReturn({ sliceOrigin: { ...origin, ...wrong } }, task)).toBeNull();
  }
});
