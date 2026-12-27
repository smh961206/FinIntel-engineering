import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it } from "vitest";
import { first, last, render, session, timeline } from "../../test/liveWorkbench";
import { LiveWorkbench } from "./LiveWorkbench";

const copy = () => screen.queryByLabelText("复制选文");
const quote = () => screen.queryByLabelText("复制引用");
function select(node: HTMLElement) {
  const range = document.createRange();
  range.selectNodeContents(node);
  const selection = window.getSelection();
  if (!selection) throw Error("缺少浏览器选区");
  selection.removeAllRanges();
  selection.addRange(range);
  fireEvent(document, new Event("selectionchange"));
}

afterEach(() => window.getSelection()?.removeAllRanges());

it("页签切换时关闭选文工具，隐藏的旧选区事件不能带到新页签", () => {
  render(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  const old = screen.getByText(first.text);
  select(old);
  expect(copy()).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "时间轴" }));
  expect(copy()).toBeNull();
  select(old);
  expect(copy()).toBeNull();
  select(screen.getByText("板块观察"));
  expect(quote()).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "逐字稿" }));
  expect(quote()).toBeNull();
});

it.each(["正文更新", "来源撤下", "切换内容"])("选文在%s之后不允许沿用上次选中的文字", (change) => {
  const page = (changed: boolean) => (
    <LiveWorkbench
      session={
        changed && change === "切换内容" ? { ...session, content_id: "new-content" } : session
      }
      segments={
        !changed || change === "切换内容"
          ? [first, last]
          : change === "来源撤下"
            ? [last]
            : [{ ...first, text: "替换后的新稿", corrected_version_id: "update" }, last]
      }
      timeline={timeline}
    />
  );
  const view = render(page(false));
  select(screen.getByText(first.text));
  expect(copy()).toBeVisible();
  view.rerender(page(true));
  expect(copy()).toBeNull();
});

it("时间轴原文未改但引用时刻已变，不能继续复制旧时刻", () => {
  const page = (start_ms: number) => (
    <LiveWorkbench
      session={session}
      openPanel="时间轴"
      segments={[first]}
      timeline={{ ...timeline, entries: timeline.entries.map((e) => ({ ...e, start_ms })) }}
    />
  );
  const view = render(page(1000));
  select(screen.getByText("板块观察"));
  expect(quote()).toBeVisible();
  view.rerender(page(4000));
  expect(quote()).toBeNull();
});

it("从在播到收尾，未变的选文仍能复制，后页内容不混入原文", async () => {
  const user = userEvent.setup();
  const view = render(<LiveWorkbench session={session} segments={[first]} timeline={timeline} />);
  select(screen.getByText(first.text));
  view.rerender(
    <LiveWorkbench
      session={{
        ...session,
        session_state: "FINALIZING",
        platform_state: "OFFLINE",
        ended_at: "2026-12-26T12:30:00Z",
      }}
      segments={[first, last]}
      timeline={timeline}
    />,
  );
  await user.click(screen.getByLabelText("复制选文"));
  expect(await navigator.clipboard.readText()).toBe(first.text);
  expect(quote()).toBeNull();
});
