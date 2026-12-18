import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ReadFailure } from "./ReadFailure";
import { RefreshWarning } from "./states";

it("已有数据时以轻量状态就地重试，保留详细原因，初次失败仍明确告警", () => {
  const retry = vi.fn();
  const view = render(<ReadFailure name="博主档案" stale message="网络请求失败" retry={retry} />);
  const status = screen.getByRole("status");
  expect(status).toHaveTextContent("博主档案待更新 · 上次结果");
  expect(screen.getByTitle("网络请求失败")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "重试博主档案" }));
  expect(retry).toHaveBeenCalledOnce();
  view.rerender(<ReadFailure name="博主档案" message="读取失败，请重试" retry={retry} />);
  expect(screen.getByRole("alert")).toHaveTextContent("读取失败，请重试");
  expect(screen.queryByRole("status")).toBeNull();
});

it("任务后台读取失败显示相同轻量状态，恢复自动移除，重试期间不可重复提交", () => {
  const refetch = vi.fn().mockResolvedValue(undefined);
  const view = render(
    <RefreshWarning label="任务" query={{ isRefetchError: true, isFetching: false, refetch }} />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("任务待更新");
  fireEvent.click(screen.getByRole("button", { name: "重试任务" }));
  expect(refetch).toHaveBeenCalledOnce();
  view.rerender(
    <RefreshWarning label="任务" query={{ isRefetchError: true, isFetching: true, refetch }} />,
  );
  expect(screen.getByRole("button", { name: "重试任务" })).toBeDisabled();
  view.rerender(
    <RefreshWarning label="任务" query={{ isRefetchError: false, isFetching: false, refetch }} />,
  );
  expect(screen.queryByRole("status")).toBeNull();
});
