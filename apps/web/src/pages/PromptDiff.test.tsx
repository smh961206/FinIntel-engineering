import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { PromptDiff } from "./PromptDiff";

it("保留重复行和空行，只高亮中文段落中变化的字词", async () => {
  const user = userEvent.setup();
  const { container } = render(
    <PromptDiff
      before={"标题\n检查昨日和上周数据\n\n结尾\n结尾"}
      after={"标题\n检查今日和本周数据\n\n补充\n结尾\n结尾"}
    />,
  );
  expect(Array.from(container.querySelectorAll("del"), (node) => node.textContent)).toEqual([
    "昨",
    "上",
  ]);
  expect(Array.from(container.querySelectorAll("ins"), (node) => node.textContent)).toEqual([
    "今",
    "本",
    "补充",
  ]);
  expect(screen.queryByText("标题")).toBeNull();
  expect(screen.getAllByTitle("基准行号").map((item) => item.textContent)).toEqual(["2", "", ""]);
  expect(screen.getAllByTitle("当前行号").map((item) => item.textContent)).toEqual(["", "2", "4"]);
  await user.click(screen.getByLabelText("只看变更"));
  expect(screen.getByText("标题")).toBeVisible();
  expect(screen.getAllByText("结尾")).toHaveLength(2);
});

it("超长替换保留两版全部文本，末尾换行计入新增行", () => {
  const before = "甲".repeat(3000);
  const after = "乙".repeat(3000);
  const { container, rerender } = render(<PromptDiff before={before} after={after} />);
  expect(container.querySelector("del")?.textContent).toBe(before);
  expect(container.querySelector("ins")?.textContent).toBe(after);
  rerender(<PromptDiff before="原文" after={"原文\n"} />);
  expect(screen.getByText("+ 新增 1 行")).toBeVisible();
  expect(screen.getByText("− 删除 0 行")).toBeVisible();
});
