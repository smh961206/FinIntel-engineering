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

it("词库博主选择跨游标页可达，返回上一页仍显示当前选中的博主", async () => {
  const user = userEvent.setup();
  const first = {
    id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    name: "第一页博主",
    active: true,
    created_at: "2026-12-21T00:00:00Z",
    revision: 1,
  };
  const second = { ...first, id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", name: "第二页博主" };
  const glossary: Glossary = {
    id: null,
    creator_id: second.id,
    base_version_id: null,
    revision: 0,
    state: "seed",
    created_at: null,
    published_at: null,
    terms: [],
  };
  server.use(
    http.get("*/api/v1/creators", ({ request }) => {
      const next = new URL(request.url).searchParams.get("cursor") === "next";
      return HttpResponse.json({
        items: [next ? second : first],
        accounts: [],
        next_cursor: next ? null : "next",
      });
    }),
    http.get("*/api/v1/glossary", () => HttpResponse.json(glossary)),
    http.get("*/api/v1/glossary/versions", () => HttpResponse.json({ items: [] })),
  );
  window.history.replaceState({}, "", `/glossary/${second.id}`);
  render(<App />);
  const select = await screen.findByRole("combobox", { name: "词库范围" });
  expect(select).toHaveValue(second.id);
  await user.click(await screen.findByRole("button", { name: "下一页" }));
  expect(
    await within(select).findByRole("option", { name: "第二页博主 · 专用词库" }),
  ).toBeInTheDocument();
  expect(within(select).queryByRole("option", { name: "第一页博主 · 专用词库" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "上一页" }));
  expect(within(select).getByRole("option", { name: "第一页博主 · 专用词库" })).toBeInTheDocument();
  expect(within(select).getByRole("option", { name: "第二页博主 · 专用词库" })).toBeInTheDocument();
  expect(select).toHaveValue(second.id);
});
