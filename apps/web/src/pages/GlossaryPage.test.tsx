import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import type { Glossary } from "../api/glossary";
import type { ApiSchemas } from "../api/client";
import { server } from "../test/server";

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
  expect(screen.getByText("已发布 V1")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "版本历史" }));
  await user.click(
    await within(screen.getByRole("dialog")).findByRole("button", { name: "载入为新草稿" }),
  );
  await screen.findByText("未保存草稿");
  expect(screen.getByText("17")).toBeVisible();
  expect(screen.getByRole("button", { name: "保存草稿" })).toBeEnabled();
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
  const button = await screen.findByRole("button", { name: /博主专用.*第二页博主/, pressed: true });
  expect(cursors).toEqual([]);
  await user.click(button);
  const dialog = within(screen.getByRole("dialog", { name: "选择博主" }));
  expect(await dialog.findByText("第一页博主")).toBeVisible();
  expect(dialog.getByText(/第 1 \/ 2 页/)).toBeVisible();
  await user.click(dialog.getByRole("button", { name: "下一页" }));
  expect(await dialog.findByRole("button", { name: second.name })).toHaveAttribute(
    "aria-current",
    "true",
  );
  expect(dialog.queryByText(first.name)).toBeNull();
  await user.click(dialog.getByRole("button", { name: "上一页" }));
  expect(dialog.getByText(first.name)).toBeVisible();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(button).toHaveTextContent(second.name);
  expect(screen.getByText("专用术语")).toBeVisible();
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
  await user.click(screen.getByRole("button", { name: "博主专用", pressed: false }));
  const dialog = within(screen.getByRole("dialog"));
  const input = dialog.getByRole("textbox", { name: "搜索博主" });
  await user.type(input, "找不到");
  expect(await dialog.findByText("没有匹配的博主")).toBeVisible();
  await user.click(dialog.getByRole("button", { name: "清空博主搜索" }));
  expect(await dialog.findByText(first.name)).toBeVisible();
  await user.type(input, " sea77 ");
  expect(dialog.queryByText(first.name)).toBeNull();
  await user.click(await dialog.findByRole("button", { name: /第二页博主.*sea77/ }));
  expect(await screen.findByText("专用术语")).toBeVisible();
  expect(window.location.pathname).toBe(`/glossary/${second.id}`);
  expect(screen.getByRole("textbox", { name: "搜索词条" })).toHaveValue("");
  expect(screen.queryByText("未保存草稿")).toBeNull();
  await user.click(screen.getByRole("button", { name: "全局词库" }));
  expect(await screen.findByText("公共术语草稿")).toBeVisible();
  expect(screen.getByRole("textbox", { name: "搜索词条" })).toHaveValue("草稿");
  expect(screen.getByText("未保存草稿")).toBeVisible();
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
  await user.click(await screen.findByRole("button", { name: "博主专用" }));
  const dialog = within(screen.getByRole("dialog"));
  await user.click(await dialog.findByRole("button", { name: "下一页" }));
  expect(await dialog.findByText("下一页加载失败")).toBeVisible();
  expect(dialog.getByText(first.name)).toBeVisible();
  await user.click(dialog.getByRole("button", { name: "重试加载" }));
  expect(await dialog.findByText(second.name)).toBeVisible();
  await user.type(dialog.getByRole("textbox", { name: "搜索博主" }), "第一页");
  expect(await dialog.findByText(first.name)).toBeVisible();
  expect(dialog.queryByRole("navigation")).toBeNull();
  await user.click(dialog.getByRole("button", { name: first.name }));
  expect(await screen.findByText("专用术语")).toBeVisible();
  expect(window.location.pathname).toBe(`/glossary/${first.id}`);
});
