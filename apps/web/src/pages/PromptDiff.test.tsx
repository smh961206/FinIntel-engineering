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

it("首行长段落保留局部高亮，仅在两处变更之间标记折叠行", () => {
  const paragraph = "长段落".repeat(1000);
  const { container } = render(
    <PromptDiff
      before={`${paragraph}昨\n保留\n\n原文\n尾行`}
      after={`${paragraph}今\n保留\n\n新文\n尾行`}
    />,
  );
  expect(container.querySelector("del")?.textContent).toBe("昨");
  expect(container.querySelector("ins")?.textContent).toBe("今");
  expect(screen.getByText("省略 2 行未变内容")).toBeVisible();
  expect(screen.queryByText("省略 1 行未变内容")).toBeNull();
});

it("两栏按行对齐并给单侧空缺留位，切换布局和查看上下文保留当前差异", async () => {
  const user = userEvent.setup();
  const { container } = render(
    <PromptDiff
      before={"开头\n甲\n乙\n不变\n旧规则\n尾行"}
      after={"开头\n丙\n不变\n新规则\n尾行"}
    />,
  );
  const button = (name: string) => screen.getByRole("button", { name });
  await user.click(button("双栏"));
  expect(button("双栏")).toHaveAttribute("aria-pressed", "true");
  expect(container.querySelector('[data-change="1"]')?.children).toHaveLength(2);
  expect(screen.getByText("乙").closest(".grid")?.lastElementChild).toHaveAttribute(
    "aria-hidden",
    "true",
  );
  expect(screen.getByText("省略 1 行未变内容")).toBeVisible();
  await user.click(button("下一处变更"));
  expect(screen.getByText("2 / 2 处")).toBeVisible();
  await user.click(screen.getByLabelText("只看变更"));
  expect(screen.getAllByText("不变")).toHaveLength(2);
  await user.click(button("统一"));
  expect(screen.getByText("不变")).toBeVisible();
  expect(container.querySelector('[aria-current="true"]')).toHaveAttribute("data-change", "2");
  await user.keyboard("{F7}");
  expect(screen.getByText("1 / 2 处")).toBeVisible();
  await user.keyboard("{Shift>}{F7}{/Shift}");
  expect(screen.getByText("2 / 2 处")).toBeVisible();
  await user.selectOptions(screen.getByLabelText("跳到变更"), "1");
  expect(screen.getByText("1 / 2 处")).toBeVisible();
  await user.click(button("上一处变更"));
  expect(screen.getByText("2 / 2 处")).toBeVisible();
});

it("放大对比保留多行字词高亮、空行与版本方向，关闭后保留所选差异", async () => {
  const user = userEvent.setup();
  const { container } = render(
    <PromptDiff
      before={"甲方\n今日\n原文"}
      after={"乙方\n明日\n原文\n"}
      beforeLabel="基准 V1"
      afterLabel="当前 V2"
    />,
  );
  expect(Array.from(container.querySelectorAll("del"), (el) => el.textContent)).toEqual([
    "甲",
    "今",
  ]);
  await user.click(screen.getByRole("button", { name: "放大对比" }));
  expect(await screen.findByRole("dialog")).toBeVisible();
  expect(screen.getByText("基准 V1")).toBeVisible();
  expect(screen.getByText("当前 V2")).toBeVisible();
  expect(screen.getByTitle("空行")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "下一处变更" }));
  await user.keyboard("{Escape}");
  expect(await screen.findByText("2 / 2 处")).toBeVisible();
});
