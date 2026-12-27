import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import type { Glossary } from "../api/glossary";
import type { ApiSchemas } from "../api/client";
import { server } from "../test/server";
import { useLayoutStore } from "../stores/layoutStore";

it("搜索、新增错词、保存草稿、确认发布及打开历史版本", async () => {
  const user = userEvent.setup();
  let published: Glossary = {
    id: null,
    creator_id: null,
    base_version_id: null,
    revision: 0,
    state: "seed",
    created_at: null,
    published_at: null,
    call_counts: { 融资融券: 17 },
    terms: [{ term: "融资融券", cues: ["两融"], approved_aliases: ["融资容券"] }],
  };
  let draft: Glossary | null = null;
  const id = "00000000-0000-4000-8000-000000000091";
  let publishCount = 0;
  server.use(
    http.get("*/api/v1/glossary", () => HttpResponse.json(published)),
    http.get("*/api/v1/glossary/versions", () =>
      HttpResponse.json({ items: draft ? [draft] : [] }),
    ),
    http.get("*/api/v1/glossary/versions/:id", () => HttpResponse.json(draft)),
    http.post("*/api/v1/glossary/versions", async ({ request }) => {
      const body = (await request.json()) as ApiSchemas["GlossaryWrite"];
      expect(body).not.toHaveProperty("call_counts");
      expect(body.base_version_id).toBeNull();
      expect(body.creator_id).toBeNull();
      expect(request.headers.get("Idempotency-Key")).toBeTruthy();
      expect(body.terms).toContainEqual({
        term: "费半指数",
        cues: ["半导体"],
        approved_aliases: ["费班指数"],
      });
      draft = { ...published, id, revision: 1, state: "draft", terms: body.terms };
      return HttpResponse.json(draft);
    }),
    http.post("*/api/v1/glossary/versions/:id/publish", ({ request }) => {
      publishCount += 1;
      expect(request.headers.get("If-Match")).toBe(`"glossary-${id}-1-draft"`);
      if (!draft) return new HttpResponse(null, { status: 409 });
      published = { ...draft, state: "published", published_at: "2026-12-21T00:00:00Z" };
      draft = published;
      return HttpResponse.json({ ok: true });
    }),
  );
  window.history.replaceState({}, "", "/glossary");
  render(<App />);
  await screen.findByText("融资融券");
  expect(screen.getByRole("columnheader", { name: "调用次数" })).toBeVisible();
  expect(screen.getByText("17")).toBeVisible();
  const panelTitle = screen.getByRole("heading", { name: "词条列表" });
  expect(panelTitle).toBeVisible();
  expect(panelTitle.querySelector('svg[aria-hidden="true"]')).toHaveClass("text-accent");
  const search = screen.getByRole("textbox", { name: "搜索词条" });
  await user.type(search, "融资容券");
  expect(screen.getByText("融资融券")).toBeVisible();
  await user.clear(search);
  await user.click(screen.getByRole("button", { name: "新增词条" }));
  const dialog = screen.getByRole("dialog");
  await user.type(within(dialog).getByRole("textbox", { name: "标准词" }), "费半指数");
  await user.type(within(dialog).getByRole("textbox", { name: /关联词/ }), "半导体");
  await user.type(within(dialog).getByRole("textbox", { name: /核准错词/ }), "费班指数");
  await user.click(within(dialog).getByRole("button", { name: "确认" }));
  expect(screen.getByText("费半指数")).toBeVisible();
  expect(screen.getByRole("button", { name: "发布词库" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "保存草稿" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "发布词库" })).toBeEnabled());
  expect(publishCount).toBe(0);
  await user.click(screen.getByRole("button", { name: "发布词库" }));
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "确认发布" }));
  await screen.findByText("词库已发布");
  expect(publishCount).toBe(1);
  expect(screen.getAllByText("已发布 V1").length).toBeGreaterThan(0);
  await user.click(screen.getByRole("button", { name: "打开版本历史，当前为已发布 V1" }));
  await user.click(
    await within(screen.getByRole("dialog")).findByRole("button", { name: "已发布 V1" }),
  );
  expect(screen.queryByText("未保存修改")).not.toBeInTheDocument();
  expect(screen.getByText("17")).toBeVisible();
  expect(screen.getByRole("button", { name: "保存草稿" })).toBeDisabled();
});

it("历史词库版本只读查看，并可通过统一确认回滚为新发布版本", async () => {
  const user = userEvent.setup();
  const retired: Glossary = {
    id: "00000000-0000-4000-8000-000000000191",
    creator_id: null,
    base_version_id: null,
    revision: 1,
    state: "retired",
    created_at: "2026-12-20T00:00:00Z",
    published_at: "2026-12-20T00:00:00Z",
    call_counts: {},
    terms: [{ term: "旧版术语", cues: [], approved_aliases: [] }],
  };
  const active: Glossary = {
    ...retired,
    id: "00000000-0000-4000-8000-000000000192",
    base_version_id: retired.id,
    revision: 2,
    state: "published",
    terms: [{ term: "新版术语", cues: [], approved_aliases: [] }],
  };
  let published = active;
  let items: Glossary[] = [active, retired];
  let rollbackCount = 0;
  server.use(
    http.get("*/api/v1/glossary", () => HttpResponse.json(published)),
    http.get("*/api/v1/glossary/versions", () =>
      HttpResponse.json({
        items: items.map((item) => ({
          id: item.id,
          creator_id: item.creator_id,
          base_version_id: item.base_version_id,
          revision: item.revision,
          state: item.state,
          created_at: item.created_at,
          published_at: item.published_at,
        })),
      }),
    ),
    http.get("*/api/v1/glossary/versions/:id", ({ params }) => {
      const found = items.find((item) => item.id === params.id);
      return found ? HttpResponse.json(found) : new HttpResponse(null, { status: 404 });
    }),
    http.post("*/api/v1/glossary/versions/:id/rollback", async ({ request, params }) => {
      const target = items.find((item) => item.id === params.id);
      const body = (await request.json()) as ApiSchemas["GlossaryRollbackWrite"];
      expect(params.id).toBe(retired.id);
      expect(request.headers.get("If-Match")).toBe(`"glossary-${retired.id}-1-retired"`);
      expect(body).toEqual({
        expected_published_version_id: active.id,
        reason: "恢复旧版词库",
      });
      if (!target) return new HttpResponse(null, { status: 404 });
      items = items.map((item) =>
        item.id === active.id || item.id === published.id ? { ...item, state: "retired" } : item,
      );
      published = {
        ...target,
        id: "00000000-0000-4000-8000-000000000193",
        base_version_id: active.id,
        revision: 3,
        state: "published",
        published_at: "2026-12-22T00:00:00Z",
        created_at: "2026-12-22T00:00:00Z",
      };
      items = [published, ...items];
      rollbackCount++;
      return HttpResponse.json({ ok: true });
    }),
  );
  window.history.replaceState({}, "", "/glossary");
  render(<App />);
  expect(await screen.findByText("新版术语")).toBeVisible();
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  const history = screen.getByRole("dialog", { name: "版本历史" });
  await user.click(await within(history).findByRole("button", { name: "历史版本 V1" }));
  expect(
    await screen.findByRole("button", { name: "打开版本历史，当前为历史版本 V1" }),
  ).toBeVisible();
  expect(screen.getByText("旧版术语")).toBeVisible();
  expect(screen.getByText("当前为历史版本 V1。")).toBeVisible();
  await waitFor(() => expect(screen.getByRole("button", { name: /打开版本历史/ })).toHaveFocus());
  expect(screen.getByRole("button", { name: "保存草稿" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "新增词条" })).toBeDisabled();
  const rollback = screen.getByRole("button", { name: "回滚至此版本" });
  await user.click(rollback);
  await user.click(screen.getByRole("button", { name: "取消" }));
  await waitFor(() => expect(rollback).toHaveFocus());
  expect(rollbackCount).toBe(0);
  await user.click(rollback);
  const dialog = await screen.findByRole("dialog", { name: "确认回滚历史版本" });
  expect(dialog).toHaveTextContent("已冻结的任务保持原版本");
  await user.type(within(dialog).getByRole("textbox", { name: "人工确认说明" }), "恢复旧版词库");
  await user.click(within(dialog).getByRole("button", { name: "确认回滚" }));
  await waitFor(() => expect(rollbackCount).toBe(1));
  expect(
    await screen.findByRole("button", { name: "打开版本历史，当前为已发布 V3" }),
  ).toBeVisible();
  expect(await screen.findByText("已回滚至 V1")).toBeVisible();
});

it("词条分页限制每页行数，切换搜索条件回到第一页", async () => {
  const user = userEvent.setup();
  const terms = Array.from({ length: 51 }, (_, index) => ({
    term: `财经词条${String(index + 1).padStart(2, "0")}`,
    cues: [],
    approved_aliases: [],
  }));
  const glossary: Glossary = {
    id: null,
    creator_id: null,
    base_version_id: null,
    revision: 0,
    state: "seed",
    created_at: null,
    published_at: null,
    terms,
  };
  server.use(
    http.get("*/api/v1/glossary", () => HttpResponse.json(glossary)),
    http.get("*/api/v1/glossary/versions", () => HttpResponse.json({ items: [] })),
  );
  window.history.replaceState({}, "", "/glossary");
  render(<App />);
  expect(await screen.findByText("财经词条01")).toBeVisible();
  expect(screen.queryByText("财经词条51")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "下一页" }));
  expect(screen.getByText("财经词条51")).toBeVisible();
  expect(screen.queryByText("财经词条01")).not.toBeInTheDocument();
  const search = screen.getByRole("textbox", { name: "搜索词条" });
  await user.type(search, "51");
  expect(screen.getByText("财经词条51")).toBeVisible();
  await user.clear(search);
  expect(screen.getByText("财经词条01")).toBeVisible();
  expect(screen.queryByText("财经词条51")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "上一页" })).toBeDisabled();
});

const first = {
  id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  name: "第一页博主",
  active: true,
  live_platform: null,
  created_at: "2026-12-21T00:00:00Z",
  revision: 1,
};
const second = { ...first, id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", name: "第二页博主" };

function mockGlossaries() {
  server.use(
    http.get("*/api/v1/creators/:id", ({ params }) =>
      HttpResponse.json(params.id === second.id ? second : first),
    ),
    http.get("*/api/v1/glossary", ({ request }) => {
      const owner = new URL(request.url).searchParams.get("creator_id");
      return HttpResponse.json({
        id: null,
        creator_id: owner,
        base_version_id: null,
        revision: 0,
        state: "seed",
        created_at: null,
        published_at: null,
        terms: [{ term: owner ? "专用术语" : "公共术语", cues: [], approved_aliases: [] }],
      } satisfies Glossary);
    }),
    http.get("*/api/v1/glossary/versions", () => HttpResponse.json({ items: [] })),
  );
}

it("直接进入专用词库就能看到博主名，选择器翻页及取消不改变当前词库", async () => {
  const user = userEvent.setup();
  mockGlossaries();
  const cursors: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/creators", ({ request }) => {
      const cursor = new URL(request.url).searchParams.get("cursor");
      cursors.push(cursor);
      return HttpResponse.json({
        items: [cursor ? second : first],
        accounts: [],
        next_cursor: cursor ? null : "next",
        total_count: 11,
      });
    }),
  );
  window.history.replaceState({}, "", `/glossary/${second.id}`);
  render(<App />);
  const directory = await screen.findByRole("complementary", { name: "词库目录" });
  const button = await within(directory).findByRole("button", { name: new RegExp(second.name) });
  expect(button).toHaveAttribute("aria-pressed", "true");
  expect(await within(directory).findByText("第一页博主")).toBeVisible();
  expect(within(directory).getByText(/第 1 \/ 2 页/)).toBeVisible();
  await user.click(within(directory).getByRole("button", { name: "下一页" }));
  expect(
    await within(directory).findByRole("button", { name: new RegExp(second.name) }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(within(directory).queryByText(first.name)).toBeNull();
  await user.click(within(directory).getByRole("button", { name: "上一页" }));
  expect(within(directory).getByText(first.name)).toBeVisible();
  expect(screen.getByText("专用术语")).toBeVisible();
  expect(window.location.pathname).toBe(`/glossary/${second.id}`);
  expect(cursors).toEqual([null, "next"]);
});

it("按账号搜索全部博主，切换专用词库再返回全局时保留词条搜索和未保存草稿", async () => {
  const user = userEvent.setup();
  mockGlossaries();
  server.use(
    http.get("*/api/v1/creators", ({ request }) => {
      const params = new URL(request.url).searchParams;
      const q = params.get("q");
      const items = q === "sea77" && !params.has("cursor") ? [second] : q ? [] : [first];
      return HttpResponse.json({
        items,
        accounts: [{ creator_id: second.id, platform: "douyin", douyin_handle: "sea77" }],
        next_cursor: null,
        total_count: items.length,
      });
    }),
  );
  window.history.replaceState({}, "", "/glossary");
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "编辑 公共术语" }));
  const edit = within(screen.getByRole("dialog"));
  await user.type(edit.getByRole("textbox", { name: "标准词" }), "草稿");
  await user.click(edit.getByRole("button", { name: "确认" }));
  await user.type(screen.getByRole("textbox", { name: "搜索词条" }), "草稿");
  const directory = screen.getByRole("complementary", { name: "词库目录" });
  const input = within(directory).getByRole("textbox", { name: "搜索词库" });
  await user.type(input, "找不到");
  expect(await within(directory).findByText("没有匹配的博主")).toBeVisible();
  await user.click(within(directory).getByRole("button", { name: "清空词库搜索" }));
  expect(await within(directory).findByText(first.name)).toBeVisible();
  await user.type(input, " sea77 ");
  expect(within(directory).queryByText(first.name)).toBeNull();
  await user.click(await within(directory).findByRole("button", { name: /第二页博主.*sea77/ }));
  expect(await screen.findByText("专用术语")).toBeVisible();
  expect(window.location.pathname).toBe("/glossary");
  expect(screen.getByRole("textbox", { name: "搜索词条" })).toHaveValue("");
  expect(within(directory).getByRole("button", { name: /全局词库/ })).toHaveTextContent(
    "未保存修改",
  );
  await user.click(within(directory).getByRole("button", { name: /全局词库/ }));
  expect(await screen.findByText("公共术语草稿")).toBeVisible();
  expect(screen.getByRole("textbox", { name: "搜索词条" })).toHaveValue("草稿");
  expect(screen.getAllByText("未保存修改").length).toBeGreaterThan(0);
  expect(window.location.pathname).toBe("/glossary");
});

it("博主续页失败保留当前页，可重试并从第二页发起新搜索", async () => {
  const user = userEvent.setup();
  mockGlossaries();
  let failed = false;
  server.use(
    http.get("*/api/v1/creators", ({ request }) => {
      const params = new URL(request.url).searchParams;
      const next = params.has("cursor");
      const filtered = params.has("q");
      if (next && !failed) {
        failed = true;
        return HttpResponse.json({ status: 400 }, { status: 400 });
      }
      return HttpResponse.json({
        items: [next ? second : first],
        accounts: [],
        next_cursor: next || filtered ? null : "next",
        total_count: filtered ? 1 : 11,
      });
    }),
  );
  window.history.replaceState({}, "", "/glossary");
  render(<App />);
  const directory = await screen.findByRole("complementary", { name: "词库目录" });
  expect(await within(directory).findByText(first.name)).toBeVisible();
  await user.click(within(directory).getByRole("button", { name: "下一页" }));
  expect(await within(directory).findByText("下一页加载失败")).toBeVisible();
  expect(within(directory).getByText(first.name)).toBeVisible();
  await user.click(within(directory).getByRole("button", { name: "重试加载" }));
  expect(await within(directory).findByText(second.name)).toBeVisible();
  await user.type(within(directory).getByRole("textbox", { name: "搜索词库" }), "第一页");
  expect(await within(directory).findByText(first.name)).toBeVisible();
  expect(within(directory).queryByRole("navigation")).toBeNull();
  await user.click(within(directory).getByRole("button", { name: new RegExp(first.name) }));
  expect(await screen.findByText("专用术语")).toBeVisible();
  expect(window.location.pathname).toBe("/glossary");
});

function renderGlossaryDrafts(count: number, published: boolean) {
  const active: Glossary = {
    id: published ? "00000000-0000-4000-8000-000000000091" : null,
    creator_id: null,
    base_version_id: null,
    revision: published ? 1 : 0,
    state: published ? "published" : "seed",
    created_at: published ? "2026-12-21T00:00:00Z" : null,
    published_at: published ? "2026-12-21T00:00:00Z" : null,
    call_counts: { 融资融券: 17 },
    terms: [{ term: "融资融券", cues: ["两融"], approved_aliases: ["融资容券"] }],
  };
  const drafts = Array.from({ length: count }, (_, index): Glossary => {
    const revision = count + 1 - index;
    return {
      ...active,
      id: `00000000-0000-4000-8000-${String(90 + revision).padStart(12, "0")}`,
      base_version_id: active.id,
      revision,
      state: "draft",
      published_at: null,
      terms: [
        ...active.terms,
        { term: "费半指数", cues: ["半导体"], approved_aliases: ["费班指数"] },
      ],
    };
  });
  const versions = published ? [...drafts, active] : drafts;
  server.use(
    http.get("*/api/v1/glossary", () => HttpResponse.json(active)),
    http.get("*/api/v1/glossary/versions", () => HttpResponse.json({ items: versions })),
    http.get("*/api/v1/glossary/versions/:id", ({ params }) =>
      HttpResponse.json(versions.find((item) => item.id === params.id)),
    ),
    http.post("*/api/v1/glossary/versions/:id/discard", ({ request, params }) => {
      const draft = drafts.find((item) => item.id === params.id);
      if (draft?.state !== "draft") return new HttpResponse(null, { status: 409 });
      expect(request.headers.get("If-Match")).toBe(
        `"glossary-${draft.id}-${draft.revision}-draft"`,
      );
      draft.state = "discarded";
      return HttpResponse.json({ ok: true });
    }),
  );
  window.history.replaceState({}, "", "/glossary");
  return { ...render(<App />), drafts };
}

it("保存草稿后可丢弃，已丢弃列表只读查看词条", async () => {
  const user = userEvent.setup();
  renderGlossaryDrafts(1, true);
  await screen.findByText("融资融券");
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  const history = screen.getByRole("dialog", { name: "版本历史" });
  await user.click(await within(history).findByRole("button", { name: "草稿 V2" }));
  expect(await screen.findByRole("button", { name: "打开版本历史，当前为草稿 V2" })).toBeVisible();
  expect(screen.getByText("费半指数")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "丢弃草稿" }));
  await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "确认丢弃" }));
  await screen.findByText("已丢弃草稿 V2");
  expect(screen.queryByText("费半指数")).not.toBeInTheDocument();
  expect(screen.getAllByText("已发布 V1").length).toBeGreaterThan(0);
  await user.click(screen.getByRole("button", { name: /打开版本历史/ }));
  const sheet = screen.getByRole("dialog", { name: "版本历史" });
  expect(within(sheet).queryByRole("button", { name: "草稿 V2" })).not.toBeInTheDocument();
  await user.click(within(sheet).getByRole("button", { name: "已丢弃" }));
  await user.click(within(sheet).getByText("已丢弃 V2"));
  expect(await within(sheet).findByText("费半指数")).toBeVisible();
});

it.each([
  [true, "当前发布版", "已发布 V1"],
  [false, "初始词库", "初始词库"],
] as const)(
  "连续丢弃保留词库抽屉和阅读位置，仅丢弃选中草稿时切回对应版本（已有发布版 %s）",
  async (published, fallback, label) => {
    const user = userEvent.setup();
    renderGlossaryDrafts(13, published);
    await user.click(await screen.findByRole("button", { name: /打开版本历史/ }));
    await user.click(await screen.findByRole("button", { name: "下一页" }));
    await user.click(await screen.findByRole("button", { name: "草稿 V3" }));
    await user.click(await screen.findByRole("button", { name: "打开版本历史，当前为草稿 V3" }));
    const sheet = await screen.findByRole("dialog", { name: "版本历史" });
    const history = within(sheet);
    const body = sheet.querySelector('[data-dialog-section="body"]');
    if (!body) throw new Error("缺少版本历史滚动区");
    body.scrollTop = 45;
    for (const revision of [4, 3]) {
      await user.click(history.getByRole("button", { name: `丢弃 V${revision} 草稿` }));
      const confirmation = screen.getByRole("dialog", { name: `丢弃草稿 V${revision}？` });
      expect(confirmation).toHaveTextContent(
        revision === 3 ? `丢弃后将切回${fallback}。` : "丢弃后仍保留当前查看的版本。",
      );
      await user.click(within(confirmation).getByRole("button", { name: "确认丢弃" }));
      await waitFor(() => expect(confirmation).not.toBeInTheDocument());
      expect(sheet).toBeVisible();
      expect(history.getByRole("status")).toHaveTextContent(`已丢弃草稿 V${revision}`);
      await waitFor(() =>
        expect(history.queryByRole("button", { name: `草稿 V${revision}` })).toBeNull(),
      );
      expect(history.getByRole("navigation", { name: "分页" })).toHaveTextContent("第 2 / 2 页");
      expect(history.getByRole("button", { name: `草稿 V${revision - 1}` })).toHaveFocus();
      if (revision === 4)
        expect(history.getByRole("button", { name: "草稿 V3" })).toHaveAttribute(
          "aria-pressed",
          "true",
        );
      expect(body).toBeInTheDocument();
      expect(body.scrollTop).toBe(45);
    }
    await user.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: `打开版本历史，当前为${label}` })).toBeVisible();
    expect(screen.queryByText("费半指数")).not.toBeInTheDocument();
  },
);

it("不同词库独立保留词条分页和搜索选区，返回时焦点仍在目录", async () => {
  const user = userEvent.setup();
  mockGlossaries();
  server.use(
    http.get("*/api/v1/creators", () =>
      HttpResponse.json({ items: [first], accounts: [], next_cursor: null, total_count: 1 }),
    ),
    http.get("*/api/v1/glossary", ({ request }) => {
      const owner = new URL(request.url).searchParams.get("creator_id");
      return HttpResponse.json({
        id: null,
        creator_id: owner,
        base_version_id: null,
        revision: 0,
        state: "seed",
        created_at: null,
        published_at: null,
        terms: Array.from({ length: 51 }, (_, index) => ({
          term: (owner ? "专用术语" : "全局术语") + String(index + 1),
          cues: [],
          approved_aliases: [],
        })),
      } satisfies Glossary);
    }),
  );
  window.history.replaceState({}, "", "/glossary");
  render(<App />);
  const field = await screen.findByRole<HTMLInputElement>("textbox", { name: "搜索词条" });
  await user.type(field, "全局术语");
  await user.click(screen.getByRole("button", { name: "下一页" }));
  expect(screen.getByText("全局术语51")).toBeVisible();
  await user.click(field);
  field.setSelectionRange(1, 3, "backward");
  const directory = within(screen.getByRole("complementary", { name: "词库目录" }));
  await user.click(await directory.findByRole("button", { name: /第一页博主/ }));
  expect(await screen.findByText("专用术语1")).toBeVisible();
  expect(screen.getByRole("textbox", { name: "搜索词条" })).toHaveValue("");
  const global = directory.getByRole("button", { name: /全局词库/ });
  await user.click(global);
  expect(screen.getByText("全局术语51")).toBeVisible();
  const restored = screen.getByRole<HTMLInputElement>("textbox", { name: "搜索词条" });
  expect(restored).toHaveValue("全局术语");
  expect([restored.selectionStart, restored.selectionEnd, restored.selectionDirection]).toEqual([
    1,
    3,
    "backward",
  ]);
  expect(global).toHaveFocus();
});

it("词条弹窗取消回到触发按钮，重命名后跟随新词条，删空后回到新增", async () => {
  const user = userEvent.setup();
  mockGlossaries();
  window.history.replaceState({}, "", "/glossary");
  render(<App />);
  const edit = await screen.findByRole("button", { name: "编辑 公共术语" });
  await user.click(edit);
  await user.keyboard("{Escape}");
  await waitFor(() => expect(edit).toHaveFocus());
  await user.click(edit);
  const dialog = within(screen.getByRole("dialog"));
  await user.type(dialog.getByRole("textbox", { name: "标准词" }), "修改");
  await user.click(dialog.getByRole("button", { name: "确认" }));
  const renamed = screen.getByRole("button", { name: "编辑 公共术语修改" });
  await waitFor(() => expect(renamed).toHaveFocus());
  const remove = screen.getByRole("button", { name: "删除 公共术语修改" });
  await user.click(remove);
  await user.click(screen.getByRole("button", { name: "取消" }));
  await waitFor(() => expect(remove).toHaveFocus());
  await user.click(remove);
  await user.click(screen.getByRole("button", { name: "删除" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "新增词条" })).toHaveFocus());
});

it("词条搜索刷新时不额外保存搜索内容，忽略过期版本或非法选区", async () => {
  const user = userEvent.setup();
  mockGlossaries();
  window.history.replaceState({}, "", "/glossary");
  const current = render(<App />);
  const field = await screen.findByRole<HTMLInputElement>("textbox", { name: "搜索词条" });
  await user.type(field, "公共术语");
  field.setSelectionRange(1, 3, "forward");
  window.dispatchEvent(new Event("pagehide"));
  const key = "glossary-selection:global";
  const store = useLayoutStore.getState();
  const saved = JSON.parse(store.viewStates["/glossary"]?.values[key] ?? "null") as Record<
    string,
    unknown
  >;
  expect(saved).toEqual({ revision: "seed", length: 4, start: 1, end: 3, direction: "forward" });
  current.unmount();
  for (const patch of [{ revision: "旧版本" }, { direction: "错误" }, { start: -1 }, { end: 5 }]) {
    store.setTabValue("/glossary", key, JSON.stringify({ ...saved, ...patch }));
    const view = render(<App />);
    const restored = await screen.findByRole<HTMLInputElement>("textbox", { name: "搜索词条" });
    expect(restored).toHaveValue("公共术语");
    expect(restored.selectionStart).toBe(restored.selectionEnd);
    expect(restored).not.toHaveFocus();
    view.unmount();
  }
});

function mockTermCount(count: number) {
  const glossary: Glossary = {
    id: null,
    creator_id: null,
    base_version_id: null,
    revision: 0,
    state: "seed",
    created_at: null,
    published_at: null,
    terms: Array.from({ length: count }, (_, index) => ({
      term: "指标" + String(index + 1),
      cues: [],
      approved_aliases: [],
    })),
  };
  server.use(
    http.get("*/api/v1/glossary", () => HttpResponse.json(glossary)),
    http.get("*/api/v1/glossary/versions", () => HttpResponse.json({ items: [] })),
  );
  window.history.replaceState({}, "", "/glossary");
}

it.each(["删除", "改名"])("末页只剩一条，%s后不再匹配时回到上一页末行", async (action) => {
  const user = userEvent.setup();
  mockTermCount(51);
  render(<App />);
  await user.type(await screen.findByRole("textbox", { name: "搜索词条" }), "指标");
  await user.click(screen.getByRole("button", { name: "下一页" }));
  if (action === "删除") {
    await user.click(screen.getByRole("button", { name: "删除 指标51" }));
    await user.click(screen.getByRole("button", { name: "删除" }));
  } else {
    await user.click(screen.getByRole("button", { name: "编辑 指标51" }));
    const edit = within(screen.getByRole("dialog"));
    const name = edit.getByRole("textbox", { name: "标准词" });
    await user.clear(name);
    await user.type(name, "已更名");
    await user.click(edit.getByRole("button", { name: "确认" }));
  }
  const last = screen.getByRole("button", { name: "编辑 指标50" });
  await waitFor(() => expect(last).toHaveFocus());
});

it("新增达到词条上限，返回可继续操作的搜索框", async () => {
  const user = userEvent.setup();
  mockTermCount(4999);
  render(<App />);
  const add = await screen.findByRole("button", { name: "新增词条" });
  await user.click(add);
  const dialog = within(screen.getByRole("dialog"));
  await user.type(dialog.getByRole("textbox", { name: "标准词" }), "新增词");
  await user.click(dialog.getByRole("button", { name: "确认" }));
  expect(add).toBeDisabled();
  const search = screen.getByRole("textbox", { name: "搜索词条" });
  await waitFor(() => expect(search).toHaveFocus());
});

it("关闭词条弹窗后手动切到搜索，延迟回焦不抢占", async () => {
  const user = userEvent.setup();
  mockTermCount(2);
  render(<App />);
  const edit = await screen.findByRole("button", { name: "编辑 指标1" });
  const search = screen.getByRole("textbox", { name: "搜索词条" });
  await user.click(edit);
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  search.focus();
  // Radix 的关闭回调在下一次事件循环执行。
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(search).toHaveFocus();
});

it.each(["discarded", "other", "denied", "updated"])(
  "恢复词库已保存草稿须重新核验版本、归属和可读性（%s）",
  async (mode) => {
    const user = userEvent.setup();
    const view = renderGlossaryDrafts(1, true);
    await user.click(await screen.findByRole("button", { name: /打开版本历史/ }));
    await user.click(await screen.findByRole("button", { name: "草稿 V2" }));
    await screen.findByText("费半指数");
    view.unmount();
    const next = {
      ...view.drafts[0],
      terms: [{ term: "服务端原件", cues: [], approved_aliases: [] }],
    };
    server.use(
      http.get("*/api/v1/glossary/versions/:id", () => {
        if (mode === "denied") return HttpResponse.json({ title: "无权访问" }, { status: 403 });
        if (mode === "other") return HttpResponse.json({ ...next, creator_id: "wrong" });
        if (mode === "discarded") return HttpResponse.json({ ...next, state: "discarded" });
        return HttpResponse.json(next);
      }),
    );
    render(<App />);
    if (mode === "updated") {
      expect(await screen.findByText("服务端原件")).toBeVisible();
      expect(screen.getByRole("button", { name: "发布词库" })).toBeEnabled();
    } else {
      await user.click(await screen.findByRole("button", { name: "返回当前词库" }));
      expect(await screen.findByText("融资融券")).toBeVisible();
      expect(screen.getByRole("button", { name: "发布词库" })).toBeDisabled();
      expect(screen.queryByText("服务端原件")).toBeNull();
    }
    expect(screen.queryByText("费半指数")).toBeNull();
  },
);
