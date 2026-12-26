import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { Button } from "./button";

it.each(["iconCompact", "compact"] as const)(
  "窄处加载文案整体换行隐藏，%s 按钮保留原可访问名称",
  (size) => {
    render(
      <Button size={size} loading loadingLabel="正在检查连接">
        检查连接
      </Button>,
    );
    const button = screen.getByRole("button", { name: "检查连接" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("aria-busy", "true");
    expect(button).toHaveClass("grid-cols-1");
    const label = screen.getByText("正在检查连接");
    expect(label).toHaveClass("shrink-0", "whitespace-nowrap");
    expect(label.parentElement).toHaveClass("flex-wrap", "h-4", "overflow-hidden");
    expect(label.previousElementSibling?.tagName.toLowerCase()).toBe("svg");
  },
);
