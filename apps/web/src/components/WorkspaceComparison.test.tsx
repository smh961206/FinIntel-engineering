import { act, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it, vi } from "vitest";
import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";
import { server } from "../test/server";
import { taskFixture } from "../test/fixtures";
import { comparisonLabel } from "./useComparison";

const left = "/tasks/" + taskFixture.id;
const right = "/tasks/00000000-0000-4000-8000-000000000112";

it("仅为可信任务详情提供并排对照，拒绝重复来源与写操作页", () => {
  expect(comparisonLabel(left, left)).toBe("复制视图并对照");
  expect(comparisonLabel(right, left)).toBe("与当前页并排对照");
  for (const path of [
    "/tasks",
    "/settings/providers",
    "/prompts",
    "/live/abc",
    left + "?from=live&from=live",
    left + "?next=/tasks",
  ]) {
    expect(comparisonLabel(path, left)).toBeNull();
  }
});

it("用两个任务标签对照，保留各自位置，分隔条键盘可调，关闭来源结束对照", async () => {
  const user = userEvent.setup();
  const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1100);
  try {
    server.use(
      http.get("*/api/v1/tasks/:taskId", ({ params }) =>
        HttpResponse.json({
          ...taskFixture,
          id: params.taskId,
          context: {
            content_title: params.taskId === taskFixture.id ? "左侧结果" : "右侧结果",
            bills: [],
          },
        }),
      ),
      http.get("*/api/v1/tasks/:taskId/attempts", () =>
        HttpResponse.json({ items: [], next_cursor: null }),
      ),
    );
    useLayoutStore.setState({
      tabs: [
        { path: "/", title: "总览" },
        { path: left, title: "任务详情" },
        { path: right, title: "任务详情" },
      ],
      viewStates: { [right]: { scrollTop: 102, values: {} } },
    });
    window.history.replaceState({}, "", left);
    render(<App />);
    const primary = await screen.findByRole("tabpanel");
    expect(await within(primary).findByText("左侧结果")).toBeVisible();
    const target = screen.getAllByRole("tab").find((t) => t.dataset.tabPath === right);
    if (!target) throw new Error("未打开右侧任务");
    const open = async () => {
      fireEvent.contextMenu(target);
      await user.click(screen.getByRole("menuitem", { name: "与当前页并排对照" }));
      return screen.findByRole("region", { name: "对照内容" });
    };
    primary.scrollTop = 80;
    const secondary = await open();
    expect(await within(secondary).findByText("右侧结果")).toBeVisible();
    expect(window.location.pathname).toBe(left);
    expect(secondary.scrollTop).toBe(102);
    const separator = screen.getByRole("separator", { name: "调整对照列宽" });
    fireEvent.keyDown(separator, { key: "ArrowRight" });
    expect(separator).toHaveAttribute("aria-valuenow", "55");
    fireEvent.keyDown(separator, { key: "Home" });
    expect(separator.getAttribute("aria-valuenow")).toEqual(
      separator.getAttribute("aria-valuemin"),
    );
    fireEvent.doubleClick(separator);
    expect(separator).toHaveAttribute("aria-valuenow", "50");
    Object.defineProperty(separator, "setPointerCapture", { configurable: true, value: vi.fn() });
    fireEvent.pointerDown(separator, { button: 0, pointerId: 1, clientX: 500 });
    fireEvent.pointerUp(separator, { pointerId: 2, clientX: 900 });
    expect(separator).toHaveAttribute("aria-valuenow", "50");
    fireEvent.pointerUp(separator, { pointerId: 1, clientX: 554 });
    expect(separator).toHaveAttribute("aria-valuenow", "55");
    fireEvent.pointerDown(separator, { button: 0, pointerId: 3, clientX: 554 });
    fireEvent.pointerMove(separator, { pointerId: 3, clientX: 500 });
    fireEvent.pointerCancel(separator, { pointerId: 3, clientX: 0 });
    fireEvent.pointerUp(separator, { pointerId: 3, clientX: 20 });
    expect(separator).toHaveAttribute("aria-valuenow", "50");
    secondary.scrollTop = 247;
    await user.click(screen.getByRole("button", { name: "退出对照" }));
    expect(primary.scrollTop).toBe(80);
    expect(primary).toHaveFocus();
    expect((await open()).scrollTop).toBe(247);
    const activeTab = screen.getByRole("tab", { selected: true });
    activeTab.focus();
    act(() => useLayoutStore.getState().closeTab(right));
    await waitFor(() => expect(screen.queryByRole("region", { name: "对照内容" })).toBeNull());
    expect(activeTab).toHaveFocus();
    expect(window.location.pathname).toBe(left);
  } finally {
    width.mockRestore();
  }
});
