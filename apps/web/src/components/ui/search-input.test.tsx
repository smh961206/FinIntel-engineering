import { Search } from "lucide-react";
import { useState } from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "./dialog";
import { SearchInput } from "./search-input";

function Lookup() {
  const [value, set] = useState("沪深");
  return (
    <Dialog defaultOpen>
      <DialogContent>
        <DialogTitle icon={Search}>查找</DialogTitle>
        <DialogDescription>输入关键词</DialogDescription>
        <SearchInput label="搜索样例" value={value} onChange={set} placeholder="输入" />
      </DialogContent>
    </Dialog>
  );
}
it("中文组合输入保留内容，Esc 先清空再关闭，点击清空恢复焦点", async () => {
  const user = userEvent.setup();
  render(<Lookup />);
  const field = screen.getByRole("textbox");
  await user.click(field);
  fireEvent.keyDown(field, { key: "Escape", isComposing: true });
  expect(field).toHaveValue("沪深");
  fireEvent.keyDown(field, { key: "Escape", keyCode: 229 });
  expect(field).toHaveValue("沪深");
  await user.keyboard("{Escape}");
  expect(field).toHaveValue("");
  expect(field).toHaveFocus();
  await user.type(field, "新");
  await user.click(screen.getByRole("button", { name: "清空搜索" }));
  expect(field).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("输入法组词不提前查询，取消组词不更改原有条件，确认后只提交最终关键词", () => {
  const changed = vi.fn();
  render(<SearchInput label="查找对象" value="沪" onChange={changed} placeholder="查找" />);
  const field = screen.getByRole("textbox");
  fireEvent.compositionStart(field);
  fireEvent.change(field, { target: { value: "沪shen" } });
  expect(field).toHaveValue("沪shen");
  fireEvent.keyDown(field, { key: "Escape", isComposing: true });
  fireEvent.compositionEnd(field, { target: { value: "沪" } });
  expect(changed).not.toHaveBeenCalled();
  fireEvent.compositionStart(field);
  fireEvent.change(field, { target: { value: "沪shen" } });
  fireEvent.change(field, { target: { value: "沪深" } });
  expect(changed).not.toHaveBeenCalled();
  fireEvent.compositionEnd(field, { data: "深" });
  expect(changed).toHaveBeenCalledExactlyOnceWith("沪深");
});
