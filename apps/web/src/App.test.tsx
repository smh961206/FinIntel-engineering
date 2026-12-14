import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { App } from "./App";
import { sessionFixture } from "./test/fixtures";
import { server } from "./test/server";
import { useLayoutStore } from "./stores/layoutStore";

describe("application shell", () => {
  it("loads the formal session and renders the real-data overview", async () => {
    render(<App />);

    expect(await screen.findByRole("heading", { name: "总览" })).toBeVisible();
    expect(screen.getByRole("navigation", { name: "主导航" })).toBeInTheDocument();
    expect(screen.getAllByText("任务中心").length).toBeGreaterThan(0);
    expect(screen.getAllByText("活动任务").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Fake 环境").length).toBeGreaterThan(0);

    fireEvent.keyDown(window, { key: "k", ctrlKey: true });

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toBeVisible();
    await waitFor(() => {
      expect(screen.getByPlaceholderText("跳转到页面…")).toHaveFocus();
    });
    expect(dialog).toHaveTextContent("内容与知识库搜索 API 尚未接入");
  });

  it("does not claim logout succeeded when the server does not confirm it", async () => {
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "总览" })).toBeVisible();

    server.use(
      http.post("*/api/v1/session/logout", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Service unavailable",
            status: 503,
            detail: "Logout could not be completed",
            code: "SERVICE_UNAVAILABLE",
            request_id: "logout-test",
            retryable: true,
          },
          { status: 503 },
        ),
      ),
      http.get("*/api/v1/session", () => HttpResponse.json(sessionFixture)),
    );

    await user.click(screen.getByRole("button", { name: "注销" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "注销未被服务端确认，当前会话可能仍然有效",
    );
    expect(screen.getByTestId("overview-page")).toBeVisible();
    expect(screen.queryByRole("heading", { name: "已安全注销" })).not.toBeInTheDocument();
  });

  it("restores the task filter from the URL after a reload-equivalent remount", async () => {
    const user = userEvent.setup();
    useLayoutStore.setState({ taskStateFilter: "" });
    window.history.replaceState({}, "", "/tasks");
    const first = render(<App />);
    expect(await screen.findByRole("heading", { name: "任务中心" })).toBeVisible();

    await user.selectOptions(screen.getByLabelText("状态筛选"), "WAITING_AUTH");
    await waitFor(() => {
      expect(window.location.search).toBe("?state=WAITING_AUTH");
    });

    first.unmount();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "任务中心" })).toBeVisible();
    expect(screen.getByLabelText("状态筛选")).toHaveValue("WAITING_AUTH");
  });
});
