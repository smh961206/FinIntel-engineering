import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { type ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";
import type { ApiSchemas } from "../api/client";
import { createQueryCache } from "../api/queryCache";
import { SessionProvider } from "../session/SessionProvider";
import { useLayoutStore } from "../stores/layoutStore";
import { TabIdentityContext } from "../stores/tabState";
import { server } from "../test/server";
import { OverviewResume } from "./OverviewResume";
import { recentReadings, useReadingVisit } from "./live/useReadingVisit";

const original = useLayoutStore.getState();
const id = (i: number) => `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`;
const path = (i: number) => "/live/" + id(i);
const visit = "live.reading.visit";
const panel = "live.reading.panel";
const progress = "finintel.live.position.";
const endpoint = "*/api/v1/live-sessions/:session";
const now = Date.parse("2026-01-01T00:00:00Z");
function session(i: number): ApiSchemas["LiveSession"] {
  return {
    id: id(i),
    content_id: id(100 + i),
    creator_id: id(80),
    creator_name: "市场观察",
    title: "场次" + String(i),
    platform: "douyin",
    platform_state: "OFFLINE",
    session_state: "CLOSED",
    recording_state: "STOPPED",
    ai_state: "UNKNOWN",
    started_at: null,
    ended_at: "2026-01-01T00:00:00Z",
    recorded_ms: 1000,
    lag_ms: null,
    revision: 1,
    detected_at: "2026-01-01T00:00:00Z",
  };
}
function saved(i: number) {
  return {
    values: {
      [visit]: JSON.stringify({ content: id(100 + i), revision: 1, opened: now + i }),
      [panel]: JSON.stringify("总结"),
    },
  };
}

function open(
  node: ReactNode = <OverviewResume />,
  client = new QueryClient({ queryCache: createQueryCache() }),
) {
  return render(node, {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path(1)]}>
          <SessionProvider>{children}</SessionProvider>
        </MemoryRouter>
      </QueryClientProvider>
    ),
  });
}

afterEach(() => {
  useLayoutStore.setState(original, true);
  window.localStorage.removeItem("finintel-layout-v1");
  window.localStorage.removeItem(progress + id(3));
});

it("只给当前场次记一次访问，不保存标题正文，不因轮询改写访问时间", async () => {
  function Visit({ record }: { record: ApiSchemas["LiveSession"] }) {
    useReadingVisit(record, null);
    return <p>阅读中</p>;
  }
  const view = (n: number, revision: number) => (
    <TabIdentityContext value={path(n)}>
      <Visit record={{ ...session(n), revision }} />
    </TabIdentityContext>
  );
  const { rerender } = open(view(1, 1));
  await screen.findByText("阅读中");
  // 阅读视图先挂载，访问记录随后由 useEffect 写入。
  const previous = await waitFor(() => {
    const raw = useLayoutStore.getState().viewStates[path(1)]?.values[visit];
    expect(raw).toBeDefined();
    return raw;
  });
  const stored: unknown = JSON.parse(previous ?? "null");
  expect(stored).toMatchObject({ content: id(101), revision: 1 });
  expect(stored).toHaveProperty("opened", expect.any(Number));
  expect(previous).not.toContain("场次");
  rerender(view(1, 2));
  expect(useLayoutStore.getState().viewStates[path(1)]?.values[visit]).toBe(previous);
  rerender(view(2, 1));
  expect(useLayoutStore.getState().viewStates[path(2)]).toBeUndefined();
});

it("只按最近三项真实位置重验当前场次，已关闭标签可恢复，不请求媒体或分页", async () => {
  const requested: string[] = [];
  const viewStates = Object.fromEntries([1, 2, 3, 4].map((i) => [path(i), saved(i)]));
  viewStates[path(5)] = { values: { ...saved(5).values, [panel]: "null" } };
  useLayoutStore.setState({ viewStates });
  server.use(
    http.get("*/api/v1/live-sessions/*", ({ request }) => {
      const url = new URL(request.url);
      requested.push(url.pathname + url.search);
      return HttpResponse.json(session(Number(url.pathname.slice(-1))));
    }),
  );
  open();
  const area = within(await screen.findByRole("region", { name: "继续阅读" }));
  await waitFor(() => expect(area.getAllByRole("link")).toHaveLength(3));
  expect(area.getAllByRole("link").map((el) => el.getAttribute("href"))).toEqual([
    path(4),
    path(3),
    path(2),
  ]);
  expect(requested.sort()).toEqual([2, 3, 4].map((i) => "/api/v1/live-sessions/" + id(i)));
  expect(area.getAllByText("上次打开 01/01 08:00")).toHaveLength(3);
  expect(area.getAllByText("总结")).toHaveLength(3);
});

it.each([403, 404, "替换", "未录制"])(
  "首选条目失效 %s 后撤下旧入口，不暴露旧标题、自动补查或恢复被撤回的记录",
  async (mode) => {
    useLayoutStore.setState({
      viewStates: Object.fromEntries([1, 2, 3, 4].map((i) => [path(i), saved(i)])),
      tabHistory: [path(4)],
    });
    const client = new QueryClient({ queryCache: createQueryCache() });
    client.setQueryData(["live", "detail", id(4)], { ...session(4), title: "上次缓存标题" });
    const requested: string[] = [];
    server.use(
      http.get(endpoint, ({ params }) => {
        const key = String(params.session);
        requested.push(key);
        if (key !== id(4)) return HttpResponse.json(session(Number(key.slice(-1))));
        if (typeof mode === "number")
          return HttpResponse.json({ title: "不可读", status: mode }, { status: mode });
        return HttpResponse.json({
          ...session(4),
          ...(mode === "替换" ? { content_id: id(600) } : { recording_state: "NOT_RECORDED" }),
        });
      }),
    );
    open(<OverviewResume />, client);
    await screen.findByText(/已更换|已不可读/);
    expect(screen.queryByText(/上次缓存标题|场次4/)).toBeNull();
    expect(requested.sort()).toEqual([id(2), id(3), id(4)]);
    expect(useLayoutStore.getState().viewStates[path(4)]?.values[visit]).toBe("null");
    expect(recentReadings().some((entry) => entry.path === path(4))).toBe(false);
  },
);

it("断网与返回错误场次不展示缓存，手动重试后才允许按新版打开", async () => {
  const user = userEvent.setup();
  useLayoutStore.setState({ viewStates: { [path(1)]: saved(1) } });
  let count = 0;
  server.use(
    http.get(endpoint, () => {
      count++;
      return count === 1
        ? new HttpResponse(null, { status: 503 })
        : HttpResponse.json({ ...session(count === 2 ? 2 : 1), revision: 4 });
    }),
  );
  const client = new QueryClient({ queryCache: createQueryCache() });
  client.setQueryData(["live", "detail", id(1)], session(1));
  open(<OverviewResume />, client);
  const retry = () => screen.findByRole("button", { name: "重试续读记录" });
  await retry();
  expect(screen.queryByRole("link")).toBeNull();
  await user.click(await retry());
  await waitFor(() => expect(count).toBe(2));
  await waitFor(() => expect(screen.getByRole("button", { name: "重试续读记录" })).toBeEnabled());
  expect(screen.queryByRole("link")).toBeNull();
  await user.click(await retry());
  expect(await screen.findByText("场次已更新，打开当前内容")).toBeVisible();
  expect(screen.getByRole("link")).toHaveAttribute("href", path(1));
});

it("旧标签仅取合法阅读位置，忽略过期格式、负值、可疑路径和仅有搜索正文的标签", () => {
  window.localStorage.setItem(progress + id(3), "13000");
  useLayoutStore.setState({
    tabHistory: [
      path(1),
      path(2),
      path(3),
      path(4),
      path(5),
      path(6) + "?from=attack",
      "/live/nope",
    ],
    viewStates: {
      [path(1)]: { values: { "live.reading.search": "旧搜索内容" } },
      [path(2)]: { values: { "live.reading.transcriptScroll": "126" } },
      [path(4)]: { values: { "live.reading.transcriptScroll": "-1" } },
      [path(5)]: { values: { [visit]: "invalid", [panel]: JSON.stringify("总结") } },
      [path(6) + "?from=attack"]: saved(6),
      "/live/nope": saved(7),
    },
  });
  expect(recentReadings().map((entry) => [entry.path, entry.panel, entry.playback])).toEqual([
    [path(2), "逐字稿", false],
    [path(3), undefined, true],
  ]);
});

it("重新核对权限被拒绝后移除已展示的标题和链接", async () => {
  useLayoutStore.setState({ viewStates: { [path(1)]: saved(1) } });
  const client = new QueryClient({ queryCache: createQueryCache() });
  server.use(http.get(endpoint, () => HttpResponse.json(session(1))));
  open(<OverviewResume />, client);
  expect(await screen.findByRole("link")).toHaveAttribute("href", path(1));
  server.use(
    http.get(endpoint, () => HttpResponse.json({ title: "不可读", status: 403 }, { status: 403 })),
  );
  await act(async () => {
    await client.refetchQueries({ queryKey: ["live", "detail", id(1)] });
  });
  await screen.findByText(/已不可读/);
  expect(screen.queryByText("场次1")).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
});

it("总结不再可读时标明回退，旧会话的本机进度只承诺打开当前资料", async () => {
  window.localStorage.setItem(progress + id(3), "17000");
  useLayoutStore.setState({
    tabHistory: [path(3)],
    viewStates: { [path(1)]: saved(1) },
  });
  server.use(
    http.get(endpoint, ({ params }) =>
      HttpResponse.json(
        params.session === id(1)
          ? { ...session(1), session_state: "ACTIVE", platform_state: "LIVE", ended_at: null }
          : session(3),
      ),
    ),
  );
  open();
  expect(await screen.findByText("总结暂不可用，打开逐字稿")).toBeVisible();
  expect(await screen.findByText("旧记录未保存版本，打开当前内容")).toBeVisible();
  expect(screen.getByRole("link", { name: /场次1/ })).toHaveAttribute("href", path(1));
  expect(screen.getByRole("link", { name: /场次3/ })).toHaveAttribute("href", path(3));
  expect(window.localStorage.getItem(progress + id(3))).toBe("17000");
});
