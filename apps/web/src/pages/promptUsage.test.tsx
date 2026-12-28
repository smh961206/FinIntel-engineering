import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { beforeAll, expect, it } from "vitest";
import { App } from "../App";
import { canReopenTab } from "../stores/closedTabPath";
import { server } from "../test/server";
import { taskFixture } from "../test/fixtures";
import { usageParams } from "./promptUsage";

beforeAll(async () => {
  await Promise.all([import("./TasksPage"), import("./PromptsPage")]);
});
const template = "00000000-0000-4000-8000-000000000025";
const version = "00000000-0000-4000-8000-000000000225";
const session = "00000000-0000-4000-8000-000000000111";
const anchor = usageParams(template, version, "preview");
const source =
  "/tasks?" +
  new URLSearchParams({ from: "prompt-template", ...anchor, prompt_usage: "review" }).toString();
const picked = "&live_session_id=" + session + "&picked=1";

function setup(options: { legacy?: boolean; wrong?: boolean } = {}) {
  const calls: URLSearchParams[] = [];
  const selected = {
    id: version,
    template_id: options.wrong ? session : template,
    revision: 2,
    state: "retired",
    body: "历史校对",
    required_payload_keys: ["segments"],
    model_role: "fast",
    created_at: "2026-12-21T00:00:00Z",
    change_reason: null,
    output_schema: {},
    allowed_modes: ["pipeline"],
  };
  server.use(
    http.get("*/api/v1/prompts", () =>
      HttpResponse.json({
        items: [
          {
            id: template,
            key: "PT-025",
            name: "逐字稿校对",
            integration: "pilot",
            revision: 3,
            published_version_id: session,
          },
        ],
        next_cursor: null,
      }),
    ),
    http.get("*/api/v1/prompts/:id/versions", () =>
      HttpResponse.json({
        items: [{ ...selected, id: session, state: "published", revision: 3 }, selected],
        next_cursor: null,
        total_count: 2,
      }),
    ),
    http.get("*/api/v1/prompts/:id/tests", () => HttpResponse.json({ items: [] })),
    http.get("*/api/v1/prompt-versions/:id", ({ params }) =>
      HttpResponse.json(
        params.id === version
          ? selected
          : { ...selected, id: session, revision: 3, state: "published" },
      ),
    ),
    http.get("*/api/v1/live-sessions/:id", () => HttpResponse.json({}, { status: 404 })),
    http.get("*/api/v1/tasks", ({ request }) => {
      const params = new URL(request.url).searchParams;
      calls.push(params);
      return HttpResponse.json(
        options.legacy
          ? { items: [taskFixture], total_count: 1, next_cursor: null }
          : {
              items: [],
              total_count: 0,
              next_cursor: null,
              prompt_usage: params.get("prompt_usage"),
              prompt_version_id: params.get("prompt_version_id"),
            },
      );
    }),
  );
  return calls;
}

it("历史版本的预览样本只在工作区内恢复，清除本场和切换用途不会解除版本", async () => {
  const user = userEvent.setup();
  const calls = setup();
  window.history.replaceState({}, "", source + picked + "&state=FAILED");
  render(<App />);
  expect(await screen.findByText("逐字稿校对 · V2")).toBeVisible();
  await waitFor(() => expect(calls.length).toBeGreaterThan(0));
  expect(calls[0]?.get("state")).toBe("FAILED");
  expect(calls[0]?.get("live_session_id")).toBe(session);
  await user.click(await screen.findByRole("button", { name: "清除筛选" }));
  expect(location.search).toContain("picked=1");
  await user.click(screen.getByRole("button", { name: "清除本场" }));
  expect(await screen.findByText("此版本暂无评测任务")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "正式使用" }));
  expect(await screen.findByText("此版本暂无正式使用记录")).toBeVisible();
  expect(calls.at(-1)?.get("prompt_usage")).toBe("production");
  expect(calls.every((p) => p.get("prompt_version_id") === version)).toBe(true);
  await user.click(screen.getByRole("link", { name: "返回提示词工程" }));
  const sample = await screen.findByLabelText("样本 JSON");
  expect(location.pathname).toBe("/prompts/" + template);
  await user.clear(sample);
  await user.type(sample, "仅在当前工作区");
  await user.click(screen.getByRole("button", { name: "使用记录" }));
  await user.click(screen.getByRole("link", { name: /^评测任务/ }));
  expect(await screen.findByText("此版本暂无评测任务")).toBeVisible();
  await user.click(screen.getByRole("link", { name: "返回提示词工程" }));
  expect(await screen.findByLabelText("样本 JSON")).toHaveValue("仅在当前工作区");
  expect(JSON.stringify(localStorage)).not.toContain("仅在当前工作区");
});

it("移除版本范围后保留选定直播和已确认的搜索词", async () => {
  const user = userEvent.setup();
  const calls = setup();
  window.history.replaceState({}, "", source + picked);
  render(<App />);
  await user.type(await screen.findByLabelText("搜索任务"), "校对");
  await user.click(screen.getByRole("button", { name: "移除版本范围" }));
  expect(screen.getByLabelText("搜索任务")).toHaveValue("校对");
  await waitFor(() => expect(calls.at(-1)?.get("q")).toBe("校对"));
  expect(calls.at(-1)?.get("live_session_id")).toBe(session);
  expect(calls.at(-1)?.has("prompt_usage")).toBe(false);
  expect(calls.at(-1)?.has("prompt_version_id")).toBe(false);
});

it("旧服务未确认用途时拒绝混合结果", async () => {
  setup({ legacy: true });
  window.history.replaceState({}, "", source);
  render(<App />);
  expect(await screen.findByText(/任务服务未确认提示词版本和用途/)).toBeVisible();
  expect(screen.queryByText("此版本暂无评测任务")).toBeNull();
});

it("来源模板不一致不查任务", async () => {
  const calls = setup({ wrong: true });
  window.history.replaceState({}, "", source);
  render(<App />);
  expect(await screen.findByText("无法核验提示词版本")).toBeVisible();
  expect(calls).toHaveLength(0);
});

it("拒绝冲突、缺项及重复参数，恢复标签时不放宽范围", async () => {
  expect(canReopenTab(source + picked)).toBe(true);
  expect(canReopenTab("/prompts/" + template + "?" + new URLSearchParams(anchor).toString())).toBe(
    true,
  );
  for (const invalid of [
    source + "&prompt_usage=review",
    source.replace("&prompt_usage=review", ""),
    source + "&unexpected=true",
    source + "&live_session_id=" + session,
    source + "&prompt_version_id=" + session,
    source.replace("usageVersion", "other"),
  ])
    expect(canReopenTab(invalid)).toBe(false);
  const calls = setup();
  window.history.replaceState({}, "", source + "&prompt_usage=production");
  render(<App />);
  expect(await screen.findByText(/任务来源无效/)).toBeVisible();
  expect(calls).toHaveLength(0);
});
