import { Search } from "lucide-react";
import { useState } from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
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
  await user.keyboard("{Escape}");
  expect(field).toHaveValue("");
  expect(field).toHaveFocus();
  await user.type(field, "新");
  await user.click(screen.getByRole("button", { name: "清空搜索" }));
  expect(field).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
});
