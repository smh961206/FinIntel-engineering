import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, it } from "vitest";
import { PromptTextEditor } from "./PromptTextEditor";

function Fixture({ initial }: { initial: string }) {
  const [value, setValue] = useState(initial);
  return (
    <PromptTextEditor
      title="校对"
      value={value}
      onChange={setValue}
      focused={false}
      disabled={false}
      feedback={null}
    >
      {null}
    </PromptTextEditor>
  );
}

const button = (name: string) => screen.getByRole("button", { name });
const textbox = (name: string) => screen.getByRole("textbox", { name });

it("行号保留空行，高亮不解析 HTML，不改变正文", async () => {
  const user = userEvent.setup();
  const raw = "# 约束\n\n`输入` {{变量}} **重点** <img src=x>\n";
  const { container } = render(<Fixture initial={raw} />);
  expect(container.querySelectorAll("[data-line]")).toHaveLength(4);
  expect(container.querySelector("img")).toBeNull();
  expect(screen.getByText("{{变量}}")).toHaveClass("text-warning");
  await user.click(button("行号"));
  await user.click(button("Markdown 高亮"));
  expect(container.querySelector(".prompt-mirror")).toBeNull();
  expect(textbox("模板正文")).toHaveValue(raw);
});

it("查找按字面区分大小写，前后循环，逐个或全部替换后可撤销", async () => {
  const user = userEvent.setup();
  const { container } = render(<Fixture initial={"A.*\na.*\nA.*\nA.*"} />);
  await user.click(button("查找替换"));
  const input = textbox("查找内容");
  await user.type(input, "A.*");
  expect(screen.getByText("1 / 3")).toBeVisible();
  await user.keyboard("{Shift>}{Enter}{/Shift}");
  expect(screen.getByText("3 / 3")).toBeVisible();
  expect(container.querySelector("mark")?.parentElement).toHaveAttribute("data-line", "4");
  await user.keyboard("{Enter}");
  await user.click(button("下一个匹配"));
  await user.type(textbox("替换内容"), "$&");
  await user.click(button("替换"));
  expect(textbox("模板正文")).toHaveValue("A.*\na.*\n$&\nA.*");
  await user.click(button("全部替换"));
  expect(textbox("模板正文")).toHaveValue("$&\na.*\n$&\n$&");
  await user.click(button("撤销替换"));
  expect(textbox("模板正文")).toHaveValue("A.*\na.*\n$&\nA.*");
});

it("全部替换超长时阻止写入，仍允许未超限的单次替换", async () => {
  const user = userEvent.setup();
  const original = "甲甲" + "乙".repeat(99997);
  render(<Fixture initial={original} />);
  await user.click(button("查找替换"));
  fireEvent.change(textbox("查找内容"), { target: { value: "甲" } });
  fireEvent.change(textbox("替换内容"), { target: { value: "丙丁" } });
  expect(button("全部替换")).toBeDisabled();
  expect(button("替换")).toBeEnabled();
  await user.click(button("替换"));
  expect(button("替换")).toBeDisabled();
  expect(textbox("模板正文")).toHaveValue("丙丁" + original.slice(1));
});
