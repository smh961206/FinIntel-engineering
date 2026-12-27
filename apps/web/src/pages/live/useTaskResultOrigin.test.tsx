import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { taskFixture } from "../../test/fixtures";
import { session } from "../../test/liveWorkbench";
import { server } from "../../test/server";
import { useTaskResultOrigin } from "./useTaskResultOrigin";

const live = { ...session, id: "00000000-0000-4000-8000-000000000333" };
const task = {
  ...taskFixture,
  kind: "live_segment.asr",
  content_id: live.content_id,
  context: { live_session_id: live.id, playback_start_ms: 0, sequence: 0 },
};
const source = {
  taskSession: live.id,
  taskOriginId: task.id,
  livePanel: "逐字稿",
  taskStart: 0,
  taskSequence: 0,
};
const path = "/live/" + live.id;
const endpoint = "*/api/v1/tasks/" + task.id;
function Origin() {
  const navigate = useNavigate();
  const origin = useTaskResultOrigin(source, live, live.id);
  return (
    <>
      <button onClick={() => void navigate(path, { state: source })}>再次定位</button>
      <span>{origin?.pending ? "等待核验" : origin?.task ? "允许定位" : origin?.issue}</span>
    </>
  );
}

function open() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Origin />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("同一场次重新跳入同一任务时不沿用上次权限", async () => {
  let reads = 0;
  server.use(
    http.get(endpoint, () =>
      ++reads === 1 ? HttpResponse.json(task) : HttpResponse.json({}, { status: 403 }),
    ),
  );
  open();
  await screen.findByText("允许定位");
  fireEvent.click(screen.getByText("再次定位"));
  expect(screen.queryByText("允许定位")).toBeNull();
  await screen.findByText(/无权查看来源任务/);
  expect(reads).toBe(2);
});

it("快速重复跳转取消旧核验，迟到的成功不能替代新请求的拒绝", async () => {
  const signals: AbortSignal[] = [];
  let finish!: () => void;
  const gate = new Promise<void>((resolve) => {
    finish = resolve;
  });
  server.use(
    http.get(endpoint, async ({ request }) => {
      signals.push(request.signal);
      if (signals.length === 1) {
        await gate;
        return HttpResponse.json(task);
      }
      return HttpResponse.json({}, { status: 404 });
    }),
  );
  const page = open();
  try {
    await waitFor(() => expect(signals).toHaveLength(1));
    fireEvent.click(screen.getByText("再次定位"));
    await waitFor(() => expect(signals[0]?.aborted).toBe(true));
    await screen.findByText(/来源任务已清理或不存在/);
  } finally {
    await act(async () => {
      finish();
      await gate;
    });
  }
  expect(screen.queryByText("允许定位")).toBeNull();
  expect(signals).toHaveLength(2);
  page.unmount();
});
