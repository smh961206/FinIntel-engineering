import { useState } from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { ContentTab, ContentTabs } from "./content-tabs";
import { SegmentedControl } from "./segmented-control";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./tabs";

function Reading() {
  const [view, setView] = useState("原文");
  const [grouped, setGrouped] = useState(false);
  return (
    <>
      <ContentTabs aria-label="阅读">
        {["原文", "校对稿", "差异", "历史"].map((name) => (
          <ContentTab
            key={name}
            active={name === view}
            disabled={name === "校对稿"}
            onClick={() => setView(name)}
          >
            {name}
          </ContentTab>
        ))}
      </ContentTabs>
      <SegmentedControl
        label="视图"
        options={[
          [true, "分组"],
          [false, "平铺"],
        ]}
        value={grouped}
        onChange={setGrouped}
      />
      <button type="button">关闭</button>
    </>
  );
}

it("内容组与筛选组各占一个 Tab 停靠点，方向键跳过禁用项并可环绕", async () => {
  const user = userEvent.setup();
  render(<Reading />);
  const reading = within(screen.getByRole("group", { name: "阅读" }));
  const filter = within(screen.getByRole("group", { name: "视图" }));
  await user.tab();
  expect(reading.getByRole("button", { name: "原文", pressed: true })).toHaveFocus();
  await user.keyboard("{ArrowRight}");
  expect(reading.getByRole("button", { name: "差异", pressed: true })).toHaveFocus();
  await user.keyboard("{Home}{ArrowLeft}");
  expect(reading.getByRole("button", { name: "历史", pressed: true })).toHaveFocus();
  await user.tab();
  expect(filter.getByRole("button", { name: "平铺", pressed: true })).toHaveFocus();
  await user.keyboard("{ArrowRight}");
  expect(filter.getByRole("button", { name: "分组", pressed: true })).toHaveFocus();
  await user.tab();
  expect(screen.getByRole("button", { name: "关闭" })).toHaveFocus();
  await user.tab({ shift: true });
  expect(filter.getByRole("button", { name: "分组", pressed: true })).toHaveFocus();
  expect(reading.getByRole("button", { name: "历史" })).toHaveClass("fi-content-tab");
  expect(filter.getByRole("button", { name: "分组" })).toHaveClass("fi-segment");
});

it("未选中任意筛选项时仍可通过键盘进入并选择", async () => {
  const user = userEvent.setup();
  const select = vi.fn();
  render(
    <SegmentedControl
      label="状态"
      value="历史状态"
      options={[
        ["open", "处理中"],
        ["done", "成功"],
      ]}
      onChange={select}
    />,
  );
  await user.tab();
  expect(screen.getByRole("button", { name: "处理中", pressed: false })).toHaveFocus();
  await user.keyboard("{End}");
  expect(select).toHaveBeenCalledExactlyOnceWith("done");
});

it("保留业务快捷键及原生组合键，不重复激活或提交表单", async () => {
  const user = userEvent.setup();
  const select = vi.fn();
  const custom = vi.fn();
  const submit = vi.fn();
  render(
    <form onSubmit={submit}>
      <ContentTabs
        aria-label="工作区"
        onKeyDown={(event) => {
          if (event.key === "ArrowRight") {
            event.preventDefault();
            custom();
          }
        }}
      >
        <ContentTab active>总结</ContentTab>
        <ContentTab active={false} onClick={select}>
          原文
        </ContentTab>
      </ContentTabs>
    </form>,
  );
  const current = screen.getByRole("button", { name: "总结" });
  await user.tab();
  fireEvent.keyDown(current, { key: "ArrowRight", isComposing: true });
  await user.keyboard("{Alt>}{ArrowRight}{/Alt}{Shift>}{End}{/Shift}{ArrowRight}");
  expect(custom).toHaveBeenCalledTimes(1);
  expect(select).not.toHaveBeenCalled();
  await user.keyboard("{End}");
  expect(select).toHaveBeenCalledTimes(1);
  expect(submit).not.toHaveBeenCalled();
});

it("带面板的内容页签保留 tab 语义，选中和焦点跟随实际可用按钮", async () => {
  const user = userEvent.setup();
  function Profiles() {
    const [active, setActive] = useState("overview");
    return (
      <Tabs value={active} onValueChange={setActive}>
        <TabsList aria-label="请求阶段">
          <TabsTrigger disabled value="merge">
            归并
          </TabsTrigger>
          <TabsTrigger value="overview">概览</TabsTrigger>
          <TabsTrigger value="details">详述</TabsTrigger>
        </TabsList>
        <TabsContent value="overview">概览内容</TabsContent>
        <TabsContent value="details">详述内容</TabsContent>
      </Tabs>
    );
  }
  render(<Profiles />);
  await user.tab();
  await user.keyboard("{End}");
  const selected = screen.getByRole("tab", { name: "详述", selected: true });
  expect(selected).toHaveFocus();
  expect(selected).toHaveAttribute(
    "aria-controls",
    screen.getByRole("tabpanel", { name: "详述" }).id,
  );
  await user.keyboard("{ArrowRight}");
  expect(screen.getByRole("tab", { name: "概览", selected: true })).toHaveFocus();
  await user.tab();
  expect(screen.getByRole("tabpanel", { name: "概览" })).toHaveFocus();
});
