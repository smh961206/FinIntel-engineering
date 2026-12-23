import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";

import type { ApiSchemas } from "../../api/client";
import { LiveBrief } from "./LiveBrief";

const topics: ApiSchemas["TimelineEntry"][] = [
  {
    entry_key: "later",
    position: 1,
    heading: "尾盘风险",
    summary: "关注成交量能否延续。",
    state: "CLOSED",
    part_no: 2,
    start_ms: 3_725_000,
    end_ms: 3_842_000,
    anchor_ids: ["b"],
  },
  {
    entry_key: "earlier",
    position: 0,
    heading: "开盘回顾",
    summary: "指数低开后震荡。",
    state: "CLOSED",
    part_no: 1,
    start_ms: 65_000,
    end_ms: 245_000,
    anchor_ids: ["a"],
  },
];

it("按时间展示已校验主题并明确这是可能修订的阶段速报", () => {
  render(<LiveBrief topics={topics} />);
  const article = screen.getByRole("article", { name: "下播速报" });
  expect(within(article).getByRole("heading", { name: "下播速报" })).toBeVisible();
  expect(within(article).getByRole("note")).toHaveTextContent("已通过校验的实时主题");
  expect(within(article).getByRole("note")).toHaveTextContent("已处理至 01:04:02");
  expect(within(article).getByRole("note")).toHaveTextContent("会自动替换本页");
  expect(
    within(article)
      .getAllByRole("heading", { level: 3 })
      .map((item) => item.textContent),
  ).toEqual(["开盘回顾", "尾盘风险"]);
  expect(within(article).getByText("指数低开后震荡。")).toBeVisible();
});

it("没有可用主题时不显示空速报", () => {
  const { container } = render(<LiveBrief topics={[]} />);
  expect(container).toBeEmptyDOMElement();
});
