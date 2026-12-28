import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "../../App";
import { session } from "../../test/liveWorkbench";
import { server } from "../../test/server";

const id = "abdcbabc-7360-4619-9c25-6cb25dd355f2";
const otherId = "0ba55371-ce24-4fa8-a9ac-e306c51afed1";
const live = {
  ...session,
  id,
  content_id: "05ee4cf3-1f85-40ce-abee-7d14ee0fa0e4",
  recording_state: "STOPPED",
  session_state: "CLOSED",
  ai_state: "SUCCESS",
  ended_at: session.detected_at,
};
const detail = "*/api/v1/live-sessions/" + id;
const content = "*/api/v1/contents/" + live.content_id;
const index = detail + "/playback";
const clip = (segment_id: string) => ({
  session_id: id,
  items: [{ kind: "VIDEO", segment_id, start_ms: 0, end_ms: 30000 }],
});
function begin() {
  server.use(
    http.get("*/api/v1/live-sessions/" + otherId, () =>
      HttpResponse.json({ ...live, id: otherId, recording_state: "NOT_RECORDED" }),
    ),
    http.get(content + "/transcript", () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(content + "/timeline", () => new HttpResponse(null, { status: 204 })),
    http.get(content + "/live-summary", () => new HttpResponse(null, { status: 204 })),
  );
  const sources = vi.spyOn(HTMLMediaElement.prototype, "src", "set");
  window.history.replaceState({}, "", "/live/" + id);
  render(<App />);
  return sources;
}
function visit(next: string) {
  act(() => {
    window.history.pushState({}, "", "/live/" + next);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}
function deferred() {
  let release!: () => void;
  const promise = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { release, promise };
}
afterEach(() => {
  vi.restoreAllMocks();
});

it("首次进入等待详情，不提前请求索引或录像", async () => {
  const requested = deferred();
  const gate = deferred();
  const indexGate = deferred();
  const read = vi.fn();
  const listing = vi.fn();
  server.use(
    http.get(detail, async () => {
      read();
      requested.release();
      await gate.promise;
      return HttpResponse.json(live);
    }),
    http.get(index, async () => {
      listing();
      await indexGate.promise;
      return HttpResponse.json(clip("first"));
    }),
  );
  const sources = begin();
  try {
    // 冷启动包含路由分包加载。以实际请求为界，确认请求发出时详情页已经挂载。
    await requested.promise;
    expect(screen.getByRole("status", { name: "正在读取直播详情" })).toBeInTheDocument();
    expect(read).toHaveBeenCalledOnce();
    expect(listing).not.toHaveBeenCalled();
    expect(sources).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
    gate.release();
    await waitFor(() => expect(listing).toHaveBeenCalledOnce());
    expect(screen.getByText("正在读取录像索引")).toBeInTheDocument();
    expect(screen.queryByLabelText("录像播放器")).toBeNull();
    expect(sources).not.toHaveBeenCalled();
  } finally {
    gate.release();
    indexGate.release();
  }
  expect(await screen.findByLabelText("录像播放器")).toHaveAttribute(
    "src",
    expect.stringContaining("/playback/first"),
  );
  expect(read).toHaveBeenCalledOnce();
  expect(listing).toHaveBeenCalledOnce();
  expect(sources).toHaveBeenCalledOnce();
});

it.each(["详情拒绝", "索引拒绝", "版本变化", "短期缓存", "详情暂不可用"])(
  "跨场返回遇到%s，在同场复核前不预载旧录像",
  async (kind) => {
    server.use(
      http.get(detail, () => HttpResponse.json(live)),
      http.get(index, () => HttpResponse.json(clip("old"))),
    );
    const sources = begin();
    expect(await screen.findByLabelText("录像播放器")).toHaveAttribute(
      "src",
      expect.stringContaining("/playback/old"),
    );
    visit(otherId);
    await screen.findByText("本场未录制");
    expect(screen.queryByLabelText("录像播放器")).toBeNull();
    sources.mockClear();
    const now = Date.now();
    if (kind !== "短期缓存") vi.spyOn(Date, "now").mockReturnValue(now + 20_000);
    const gate = deferred();
    const pending = vi.fn();
    const list = vi.fn();
    server.use(
      http.get(detail, async () => {
        if (kind !== "索引拒绝") {
          pending();
          await gate.promise;
        }
        if (kind === "详情暂不可用") return HttpResponse.json({}, { status: 409 });
        return kind === "详情拒绝"
          ? HttpResponse.json({}, { status: 403 })
          : HttpResponse.json({ ...live, revision: 2 });
      }),
      http.get(index, async () => {
        list();
        if (kind === "索引拒绝") {
          pending();
          await gate.promise;
        }
        return kind === "索引拒绝"
          ? HttpResponse.json({}, { status: 403 })
          : HttpResponse.json(clip("new"));
      }),
    );
    visit(id);
    try {
      await waitFor(() => expect(pending).toHaveBeenCalled());
      if (kind !== "索引拒绝") expect(list).not.toHaveBeenCalled();
      expect(sources).not.toHaveBeenCalled();
      expect(screen.queryByLabelText("录像播放器")).toBeNull();
      expect(screen.queryByRole("alert")).toBeNull();
    } finally {
      gate.release();
    }
    if (kind === "详情暂不可用") {
      const retry = await screen.findByRole("button", { name: "重试直播会话" });
      expect(sources).not.toHaveBeenCalled();
      expect(screen.queryByText("正在读取录像索引")).toBeNull();
      server.use(http.get(detail, () => HttpResponse.json(live)));
      fireEvent.click(retry);
    }
    if (kind !== "详情拒绝" && kind !== "索引拒绝") {
      expect(await screen.findByLabelText("录像播放器")).toHaveAttribute(
        "src",
        expect.stringContaining("/playback/new"),
      );
      expect(sources).toHaveBeenCalledOnce();
    } else {
      expect(await screen.findByRole("alert")).toHaveTextContent(
        kind === "详情拒绝" ? "无权查看该直播会话。" : "录像索引读取失败",
      );
      expect(screen.queryByLabelText("录像播放器")).toBeNull();
      expect(sources).not.toHaveBeenCalled();
      visit(otherId);
      await screen.findByText("本场未录制");
      const retry = deferred();
      const checking = vi.fn();
      server.use(
        http.get(detail, async () => {
          checking();
          await retry.promise;
          return HttpResponse.json(live);
        }),
        http.get(index, () => HttpResponse.json(clip("recovered"))),
      );
      visit(id);
      try {
        await waitFor(() => expect(checking).toHaveBeenCalled());
        expect(screen.queryByRole("alert")).toBeNull();
        expect(sources).not.toHaveBeenCalled();
      } finally {
        retry.release();
      }
      expect(await screen.findByLabelText("录像播放器")).toHaveAttribute(
        "src",
        expect.stringContaining("/playback/recovered"),
      );
      expect(sources).toHaveBeenCalledOnce();
    }
  },
);
