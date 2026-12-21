import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useCursorPagination, usePagination } from "../lib/usePagination";
import { Pagination } from "./Pagination";

function Local({ total, scope }: { total: number; scope: string }) {
  const list = usePagination(Array.from({ length: total }), "list", scope, 50);
  return <Pagination {...list.controls} />;
}

it("按过滤后的条数计算，整页不多算，缩页后停在有效页，搜索后回首页", () => {
  const { rerender } = render(<Local total={400} scope="" />);
  const pager = screen.getByRole("navigation");
  expect(pager).toHaveTextContent("共 400 条 · 第 1 / 8 页");
  for (let i = 1; i < 8; i++) fireEvent.click(screen.getByText("下一页"));
  expect(screen.getByText("下一页")).toBeDisabled();
  rerender(<Local total={101} scope="" />);
  expect(pager).toHaveTextContent("共 101 条 · 第 3 / 3 页");
  rerender(<Local total={99} scope="搜索" />);
  expect(pager).toHaveTextContent("共 99 条 · 第 1 / 2 页");
  rerender(<Local total={50} scope="搜索" />);
  expect(screen.queryByRole("navigation")).toBeNull();
});

it("从首屏显示实际总页数，缓存页之间不请求后端，刷新后按新总数收缩", () => {
  const fetchNextPage = vi.fn(() => Promise.resolve({ isSuccess: true }));
  function Cursor({ loaded, total }: { loaded: number; total: number }) {
    const p = useCursorPagination(
      "history",
      "",
      {
        data: { pages: Array.from({ length: loaded }, () => ({ total_count: total })) },
        hasNextPage: loaded * 10 < total,
        isFetching: false,
        isFetchingNextPage: false,
        isFetchNextPageError: false,
        fetchNextPage,
      },
      10,
    );
    return <Pagination {...p.controls} />;
  }
  const { rerender } = render(<Cursor loaded={1} total={61} />);
  const pager = screen.getByRole("navigation");
  expect(pager).toHaveTextContent("共 61 条 · 第 1 / 7 页");
  rerender(<Cursor loaded={5} total={61} />);
  for (let i = 1; i < 5; i++) fireEvent.click(screen.getByText("下一页"));
  expect(pager).toHaveTextContent("第 5 / 7 页");
  expect(pager).not.toHaveTextContent("+");
  expect(fetchNextPage).not.toHaveBeenCalled();
  rerender(<Cursor loaded={2} total={18} />);
  expect(pager).toHaveTextContent("第 2 / 2 页");
  expect(screen.getByText("下一页")).toBeDisabled();
});
