import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { DateRangePicker } from "./date-range-picker";

async function open(from = "", to = "") {
  const user = userEvent.setup();
  const onChange = vi.fn();
  render(<DateRangePicker value={{ from, to }} onChange={onChange} />);
  const trigger = screen.getByRole("button", { name: /日期范围筛选/ });
  await user.click(trigger);
  const picker = within(screen.getByRole("dialog", { name: "日期范围筛选" }));
  await picker.findByLabelText("开始日期", {}, { timeout: 4000 });
  return { user, onChange, trigger, picker };
}

it("日历支持闰日、跨月和键盘选取，确认后才提交日期", async () => {
  const { user, onChange, picker } = await open("2024-02-28");
  await user.click(picker.getByRole("button", { name: /2024年2月29日/ }));
  expect(picker.getByLabelText("结束日期")).toHaveValue("2024-02-29");
  await user.click(picker.getByLabelText("结束日期"));
  await user.click(picker.getByRole("button", { name: "下个月" }));
  const march = picker.getByRole("button", { name: /2024年3月1日/ });
  march.focus();
  await user.keyboard("{ArrowRight}{Enter}");
  expect(picker.getByLabelText("结束日期")).toHaveValue("2024-03-02");
  expect(onChange).not.toHaveBeenCalled();
  await user.click(picker.getByRole("button", { name: "应用" }));
  expect(onChange).toHaveBeenCalledExactlyOnceWith({ from: "2024-02-28", to: "2024-03-02" });
});

it.each(["开始日期", "结束日期"])("可单独指定%s，非法日期无法应用", async (name) => {
  const { user, onChange, picker } = await open();
  const field = picker.getByLabelText(name);
  const apply = picker.getByRole("button", { name: "应用" });
  fireEvent.change(field, { target: { value: "2025-02-29" } });
  expect(apply).toBeDisabled();
  expect(picker.getByRole("alert")).toHaveTextContent("有效日期");
  fireEvent.change(field, { target: { value: "2025-02-28" } });
  await user.click(apply);
  expect(onChange).toHaveBeenCalledExactlyOnceWith({
    from: name === "开始日期" ? "2025-02-28" : "",
    to: name === "结束日期" ? "2025-02-28" : "",
  });
});

it("取消时丢弃草稿，再次打开恢复原值，清空后可应用", async () => {
  const { user, trigger, picker, onChange } = await open("2026-12-01", "2026-12-03");
  await user.click(picker.getByRole("button", { name: "清空" }));
  await user.keyboard("{Escape}");
  expect(onChange).not.toHaveBeenCalled();
  await user.click(trigger);
  expect(screen.getByLabelText("开始日期")).toHaveValue("2026-12-01");
  expect(screen.getByLabelText("结束日期")).toHaveValue("2026-12-03");
  await user.click(screen.getByRole("button", { name: "清空" }));
  await user.click(screen.getByRole("button", { name: "应用" }));
  expect(onChange).toHaveBeenCalledExactlyOnceWith({ from: "", to: "" });
});
