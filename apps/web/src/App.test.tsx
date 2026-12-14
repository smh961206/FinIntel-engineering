import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { App } from "./App";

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
});
