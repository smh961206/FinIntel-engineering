import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { expect, it } from "vitest";
import { App } from "../App";
import { useLayoutStore } from "../stores/layoutStore";
import { server } from "../test/server";

const id = "00000000-0000-4000-8000-000000000021";

it.each([
  ["creators", "找不到这位博主", "返回博主管理", "重试博主详情"],
  ["tasks", "找不到这条任务", "返回任务中心", "重试"],
])(
  "%s 详情加载失败可重试，确认不存在后返回列表并关闭失效标签",
  async (path, title, back, retry) => {
    const user = userEvent.setup();
    const detail = "/" + path + "/" + id;
    const tab = detail + "?source=test";
    let status = 409;
    server.use(
      http.get("*/api/v1" + detail, () => HttpResponse.json({ detail: "原始错误" }, { status })),
      http.get("*/api/v1" + detail + "/accounts", () => HttpResponse.json({ items: [] })),
      http.get("*/api/v1/" + path, () => HttpResponse.json({ items: [], next_cursor: null })),
    );
    window.history.replaceState({}, "", tab + "#section");
    render(<App />);
    const reload = await screen.findByRole("button", { name: retry });
    expect(screen.queryByRole("link", { name: back })).toBeNull();
    status = 404;
    await user.click(reload);
    expect(await screen.findByRole("heading", { name: title })).toBeVisible();
    expect(screen.queryByText(/原始错误/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: retry })).not.toBeInTheDocument();
    const hasTab = () => useLayoutStore.getState().tabs.some((item) => item.path === tab);
    expect(hasTab()).toBe(true);
    expect(screen.queryByRole("button", { name: back })).toBeNull();
    await user.click(screen.getByRole("button", { name: "关闭标签页" }));
    await waitFor(() => expect(window.location.pathname).toBe("/" + path));
    expect(hasTab()).toBe(false);
  },
);
