import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { useState, type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";

import { recheckCredential } from "../api/credentials";
import { getHealth } from "../api/session";
import { GlossaryPage } from "../pages/GlossaryPage";
import { PromptsPage } from "../pages/PromptsPage";
import { ExternalServicesPage } from "../pages/settings/ExternalServicesPage";
import { useLayoutStore } from "../stores/layoutStore";
import { TabIdentityContext } from "../stores/tabState";
import { externalServicesFixture, sessionFixture } from "../test/fixtures";
import { server } from "../test/server";
import { SessionProvider, useSession } from "./SessionProvider";

function Workspace({ children }: { children: ReactNode }) {
  const { csrfToken, logout } = useSession();
  const [visible, setVisible] = useState(true);
  return (
    <>
      <span>{csrfToken}</span>
      <button onClick={() => void logout()}>注销</button>
      <button onClick={() => setVisible(!visible)}>切换标签</button>
      {visible && children}
    </>
  );
}

async function startSave(
  tab: string,
  key: string,
  copy: object,
  page: ReactNode,
  url: string,
  result: object,
) {
  const user = userEvent.setup();
  const client = new QueryClient();
  const setCopy = (value: object) =>
    useLayoutStore.getState().setTabValue(tab, key, JSON.stringify(value));
  const readCopy = () => useLayoutStore.getState().viewStates[tab]?.values[key];
  setCopy(copy);
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const write = vi.fn(async () => {
    await gate;
    return HttpResponse.json(result);
  });
  server.use(http.post(url, write));
  // 等待原写入的回调真正结束，即使注销已将它从缓存索引移除。
  const settled = new Promise<void>((resolve, reject) => {
    const unsubscribe = client.getMutationCache().subscribe((event) => {
      if (event.type !== "updated") return;
      if (event.action.type === "success") resolve();
      else if (event.action.type === "error")
        reject(new Error("保存失败", { cause: event.action.error }));
      else return;
      unsubscribe();
    });
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[tab]}>
        <SessionProvider>
          <Workspace>
            <TabIdentityContext.Provider value={tab}>{page}</TabIdentityContext.Provider>
          </Workspace>
        </SessionProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await user.click(
    await screen.findByRole("button", { name: tab === "/settings" ? "保存设置" : "保存草稿" }),
  );
  await waitFor(() => expect(write).toHaveBeenCalledTimes(1));
  async function loginAgain() {
    server.use(
      http.post("*/api/v1/session/logout", () => new HttpResponse(null, { status: 204 })),
      http.get("*/api/v1/session", () =>
        HttpResponse.json({
          authenticated: false,
          password_required: true,
          csrf_token: "pre-auth",
        }),
      ),
      http.post("*/api/v1/session/login", () =>
        HttpResponse.json({ ...sessionFixture, csrf_token: "new-session" }),
      ),
    );
    await user.click(screen.getByText("注销"));
    await user.click(await screen.findByText("重新连接"));
    await user.type(await screen.findByLabelText("本地密码"), "fixture");
    await user.click(screen.getByText("进入 FinIntel"));
    await screen.findByText("new-session");
    act(() => setCopy({ ...copy, key: "new-copy", dirty: true }));
    return readCopy();
  }
  async function finish() {
    await act(async () => {
      release();
      await settled;
    });
    expect(write).toHaveBeenCalledTimes(1);
  }
  return { client, user, finish, loginAgain, readCopy };
}

it("提示词旧保存不能写入新会话的版本缓存、改选版本或清除新草稿", async () => {
  const template = {
    id: "template",
    key: "PT-025",
    name: "逐字稿校对",
    integration: "pilot",
    revision: 1,
    published_version_id: "published",
  };
  const version = {
    id: "published",
    template_id: template.id,
    revision: 1,
    state: "published",
    body: "原文",
    model_role: "fast",
    schema_ref: "fixture",
    output_schema: {},
    required_payload_keys: [],
    allowed_modes: ["pipeline"],
    created_at: "2026-12-20T00:00:00Z",
    change_reason: null,
    etag: "fixture",
  };
  server.use(
    http.get("*/api/v1/prompts", () => HttpResponse.json({ items: [template], next_cursor: null })),
    http.get("*/api/v1/prompts/:id/versions", () =>
      HttpResponse.json({ items: [version], next_cursor: null }),
    ),
    http.get("*/api/v1/prompts/:id/tests", () => HttpResponse.json({ items: [] })),
    http.get("*/api/v1/prompt-versions/:id", () => HttpResponse.json(version)),
  );
  const save = await startSave(
    "/prompts",
    "prompt-editor",
    { key: "old", templateId: template.id, baseId: version.id, body: "修改", reason: "" },
    <PromptsPage />,
    "*/api/v1/prompts/:id/versions",
    { ...version, id: "old-version", state: "draft", revision: 2 },
  );
  const next = await save.loginAgain();
  await save.finish();
  expect(save.client.getQueryData(["prompt-version", "old-version"])).toBeUndefined();
  expect(
    useLayoutStore.getState().viewStates["/prompts"]?.values["prompt-version"],
  ).toBeUndefined();
  expect(save.readCopy()).toBe(next);
});

const terms = [{ term: "融资融券", cues: [], approved_aliases: [] }];

async function startGlossarySave() {
  const glossary = {
    id: null,
    creator_id: null,
    base_version_id: null,
    revision: 0,
    state: "seed",
    created_at: null,
    published_at: null,
    terms: [],
  };
  const saved = { ...glossary, id: "v1", state: "draft", revision: 1, terms };
  server.use(
    http.get("*/api/v1/glossary", () => HttpResponse.json(glossary)),
    http.get("*/api/v1/glossary/versions", () => HttpResponse.json({ items: [] })),
    http.get("*/api/v1/glossary/versions/v1", () => HttpResponse.json(saved)),
  );
  return startSave(
    "/glossary",
    "glossary-copy:global",
    { key: "old", dirty: true, base: null, terms },
    <GlossaryPage />,
    "*/api/v1/glossary/versions",
    saved,
  );
}

it("词库旧保存不能覆盖重新登录后的同范围副本", async () => {
  const save = await startGlossarySave();
  const next = await save.loginAgain();
  await save.finish();
  expect(save.readCopy()).toBe(next);
});

it("401 重验恢复访问后不接收先前的词库写回", async () => {
  const save = await startGlossarySave();
  const copy = save.readCopy();
  server.use(
    http.get("*/api/v1/health", () => HttpResponse.json({}, { status: 401 })),
    http.get("*/api/v1/session", () =>
      HttpResponse.json({ ...sessionFixture, csrf_token: "revalidated" }),
    ),
  );
  await act(async () => {
    await expect(getHealth()).rejects.toMatchObject({ status: 401 });
  });
  await screen.findByText("revalidated");
  await save.finish();
  expect(save.readCopy()).toBe(copy);
});

const policy = { ...externalServicesFixture.published.policy, a_share_provider: "tushare" };
const draft = { revision: 1, base_revision: 0, policy, state: "draft", published_at: null };
const publishUrl = "*/api/v1/external-services/drafts/:revision/publish";

it("外部服务旧草稿保存完成后不再发起发布，也不替换新会话设置", async () => {
  const publish = vi.fn(() => HttpResponse.json({ ...draft, state: "published" }));
  server.use(http.post(publishUrl, publish));
  const save = await startSave(
    "/settings",
    "external-service-policy-draft",
    { base: 0, policy, key: "old", dirty: true },
    <ExternalServicesPage />,
    "*/api/v1/external-services/drafts",
    draft,
  );
  const next = await save.loginAgain();
  await save.finish();
  expect(publish).not.toHaveBeenCalled();
  expect(save.readCopy()).toBe(next);
});

it("在途发布的旧结果不能覆盖新会话设置", async () => {
  server.use(
    http.get("*/api/v1/external-services/versions", () =>
      HttpResponse.json({ items: [draft, externalServicesFixture.published] }),
    ),
  );
  const save = await startSave(
    "/settings",
    "external-service-policy-draft",
    { base: 0, policy, key: "old", dirty: false, saved: draft },
    <ExternalServicesPage />,
    publishUrl,
    { ...draft, state: "published" },
  );
  const next = await save.loginAgain();
  await screen.findByRole("button", { name: "保存设置" });
  await save.finish();
  expect(save.readCopy()).toBe(next);
  expect(save.client.getQueryData(["external-services"])).toMatchObject({
    published: { revision: externalServicesFixture.published.revision },
  });
});

it("同一会话切换标签并刷新令牌后仍接收原词库保存结果", async () => {
  const save = await startGlossarySave();
  await save.user.click(screen.getByText("切换标签"));
  server.use(
    http.post("*/api/v1/credentials/bilibili/recheck", () =>
      HttpResponse.json({ code: "CSRF_REJECTED" }, { status: 403 }),
    ),
    http.get("*/api/v1/session", () =>
      HttpResponse.json({ ...sessionFixture, csrf_token: "refreshed" }),
    ),
  );
  await act(async () => {
    await expect(recheckCredential("bilibili", sessionFixture.csrf_token)).rejects.toMatchObject({
      status: 403,
    });
  });
  await screen.findByText("refreshed");
  await save.finish();
  await save.user.click(screen.getByText("切换标签"));
  expect(await screen.findByRole("button", { name: "发布词库" })).toBeEnabled();
});
