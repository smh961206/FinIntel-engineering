import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import type { ApiSchemas } from "../api/client";
import { TaskResultText } from "./TaskResultText";

const versions: ApiSchemas["TaskCorrectionVersions"] = {
  source_id: "638299f3-f330-4eb3-a20f-584441243677",
  source_revision: 2,
  result_revision: 4,
  result_status: "human",
};
type Edit = ApiSchemas["TaskCorrectionEdit"];
const edits: [Edit, Edit] = [
  { start: 4, end: 6, original: "中心", replacement: "中芯国际", reason: "第二处指公司" },
  { start: 7, end: 8, original: "啊", replacement: "", reason: "移除语气词" },
];
const result: ApiSchemas["TaskResultDetail"] = {
  version_id: "91d265ef-aa49-4ba4-aec3-339d9e63ed4e",
  source_text: "😀中心，中心。啊增长。",
  text: "😀中心，中芯国际。增长。",
  edits,
  correction_versions: versions,
};
const button = (name: string) => screen.getByRole("button", { name });
function show(detail: Partial<typeof result> = {}) {
  const user = userEvent.setup();
  render(<TaskResultText label="校对后逐字稿" result={{ ...result, ...detail }} />);
  return user;
}

it("复核两份冻结稿，按码点定位重复词、变长替换和删除，前后循环", async () => {
  const user = show();
  expect(button("只看修改")).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByText("输入原稿 V2")).toBeVisible();
  expect(screen.getByText("本次校对 V4")).toBeVisible();
  expect(screen.getByText(/当前稿已由人工修改/)).toBeVisible();
  await user.click(button("复制输入原稿版本编号"));
  expect(await navigator.clipboard.readText()).toBe(versions.source_id);
  const focus = screen.getByRole("region", { name: "当前修改" });
  expect(focus.querySelector("del")?.previousSibling?.textContent).toBe("😀中心，");
  expect(focus.querySelector("ins")).toHaveTextContent("中芯国际");
  expect(focus).toHaveTextContent("第二处指公司");
  await user.click(button("下一处"));
  expect(focus).toHaveTextContent("移除语气词");
  expect(focus).not.toHaveTextContent("第二处指公司");
  expect(focus).toHaveTextContent("已删除");
  expect(focus).toHaveTextContent("增长。");
  await user.click(button("全文"));
  const full = screen.getByLabelText("差异对比");
  expect(full.querySelectorAll("del")).toHaveLength(2);
  expect(full.querySelectorAll("ins")).toHaveLength(1);
  expect(screen.getByText("差异 2 / 2")).toBeVisible();
  const first = within(full).getByRole("button", { name: /查看修改.*中心/ });
  first.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByText(/第二处指公司/)).toBeVisible();
  expect(screen.getByText("差异 1 / 2")).toBeVisible();
  await user.click(button("上一处"));
  await user.click(button("下一处"));
  expect(screen.getByText("差异 1 / 2")).toBeVisible();
  await user.click(button("复制前后文本"));
  expect(await navigator.clipboard.readText()).toBe(
    "原文\n😀中心，中心。啊增长。\n\n校对后\n😀中心，中芯国际。增长。",
  );
});

it.each([
  null,
  [{ original: "中心", replacement: "中芯国际", reason: "第二处指公司" }],
  [{ ...edits[0], start: 1, end: 3 }, edits[1]],
  [edits[0]],
])("旧稿或重放不完整时按文本比对，不附会理由 %j", (records) => {
  show({ edits: records });
  const focus = within(screen.getByRole("region", { name: "当前修改" }));
  expect(focus.getByText(/未核实此处/)).toBeVisible();
  expect(focus.queryByText(/第二处指公司/)).toBeNull();
});
it("缺少输入时只读本次结果", () => {
  show({
    source_text: null,
    edits: null,
    correction_versions: {
      ...versions,
      source_id: null,
      source_revision: null,
      result_status: "unknown",
    },
  });
  expect(screen.getByText(/未核实输入原稿/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "差异对比" })).toBeNull();
  expect(screen.getByLabelText("校对后逐字稿")).toHaveTextContent(result.text);
});
it("未修改仍可查两个版本，正文只出现一次", () => {
  show({
    source_text: result.text,
    edits: [],
    correction_versions: { ...versions, result_status: "current" },
  });
  expect(screen.getByText(result.text)).toBeVisible();
  expect(button("复制校对结果版本编号")).toBeVisible();
  expect(screen.queryByRole("group", { name: "逐字稿视图" })).toBeNull();
});
