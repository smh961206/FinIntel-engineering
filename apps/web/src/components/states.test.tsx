import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { EmptyState, ErrorState, ForbiddenState, NotImplementedState } from "./states";

describe("shared state components", () => {
  it("renders distinct empty, error, forbidden and not-implemented semantics", () => {
    const { rerender } = render(<EmptyState title="暂无任务" description="当前筛选没有结果。" />);
    expect(screen.getByRole("heading", { name: "暂无任务" })).toBeVisible();

    rerender(<ErrorState description="服务不可用。" />);
    expect(screen.getByRole("alert")).toHaveTextContent("服务不可用");

    rerender(<ForbiddenState description="CSRF 校验失败。" />);
    expect(screen.getByRole("heading", { name: "访问被拒绝" })).toBeVisible();

    rerender(<NotImplementedState module="知识库" description="跨博主检索尚未开放。" />);
    expect(screen.getByRole("heading", { name: "知识库" })).toBeVisible();
    expect(screen.getByText("跨博主检索尚未开放。")).toBeVisible();
  });
});
