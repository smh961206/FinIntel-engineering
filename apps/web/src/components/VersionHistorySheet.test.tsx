import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useRef } from "react";
import { ProblemError } from "../api/client";
import { useHistoryDiscard } from "../lib/useHistoryDiscard";
import { Dialog } from "./ui/dialog";
import { VersionHistorySheet } from "./VersionHistorySheet";

function History({
  revisions,
  busy = false,
  error = null,
  nextPage = false,
  retry = vi.fn(),
}: {
  revisions: number[];
  busy?: boolean;
  error?: Error | null;
  nextPage?: boolean;
  retry?: () => Promise<unknown>;
}) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const rows = revisions.map((revision) => ({ revision, state: "draft" as const }));
  const { discarded, markDiscarded } = useHistoryDiscard(true, rows);
  return (
    <Dialog open>
      <VersionHistorySheet
        description="合成版本"
        archived={false}
        onArchivedChange={vi.fn()}
        rows={rows}
        pagination={{ page: 0, count: 1, total: rows.length, previous: vi.fn(), next: vi.fn() }}
        triggerRef={triggerRef}
        query={{
          isPending: false,
          isError: !!error,
          isRefetchError: !!error && !nextPage,
          isRefetching: false,
          isFetchNextPageError: nextPage,
          error,
          refetch: retry,
        }}
        busy={busy}
        discarded={discarded}
      >
        {({ revision }) => (
          <button
            type="button"
            aria-pressed={false}
            disabled={busy}
            onClick={() => markDiscarded(revision)}
          >
            V{revision}
          </button>
        )}
      </VersionHistorySheet>
    </Dialog>
  );
}

it("反馈三秒后消失，慢刷新在相邻版本可操作时恢复焦点且不反复抢焦点", () => {
  vi.useFakeTimers();
  try {
    const { rerender } = render(<History revisions={[3, 2, 1]} />);
    fireEvent.click(screen.getByRole("button", { name: "V2" }));
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("已丢弃草稿 V2");
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(status).toBeEmptyDOMElement();
    rerender(<History revisions={[3, 1]} busy />);
    const next = screen.getByRole("button", { name: "V1" });
    expect(next).not.toHaveFocus();
    rerender(<History revisions={[3, 1]} />);
    expect(next).toHaveFocus();
    const previous = screen.getByRole("button", { name: "V3" });
    previous.focus();
    rerender(<History revisions={[3, 1]} />);
    expect(previous).toHaveFocus();
  } finally {
    vi.useRealTimers();
  }
});

it("历史刷新失败保留可读版本并提供重试，续页失败不重复提示", () => {
  const retry = vi.fn().mockResolvedValue(undefined);
  const error = new Error("连接中断");
  const { rerender } = render(<History revisions={[3]} retry={retry} error={error} />);
  expect(screen.getByText(/版本历史待更新/)).toBeVisible();
  expect(screen.getByRole("button", { name: "V3" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "重试版本历史" }));
  expect(retry).toHaveBeenCalledOnce();
  rerender(<History revisions={[4]} />);
  expect(screen.queryByText(/版本历史待更新/)).toBeNull();
  rerender(<History revisions={[4]} error={error} nextPage />);
  expect(screen.queryByRole("button", { name: "重试版本历史" })).toBeNull();
  expect(screen.getByRole("button", { name: "V4" })).toBeVisible();
});

it("历史权限失效时不显示已缓存版本", () => {
  const error = new ProblemError(
    {
      type: "about:blank",
      title: "没有权限查看版本",
      status: 403,
      code: "FORBIDDEN",
      request_id: "test",
      retryable: false,
    },
    null,
  );
  render(<History revisions={[3]} error={error} />);
  expect(screen.getByRole("alert")).toHaveTextContent("没有权限查看版本");
  expect(screen.queryByRole("list", { name: "版本历史" })).toBeNull();
  expect(screen.queryByText("V3")).toBeNull();
});

it("移除最后一项时让键盘用户留在版本历史", () => {
  const { rerender } = render(<History revisions={[1]} />);
  fireEvent.click(screen.getByRole("button", { name: "V1" }));
  rerender(<History revisions={[]} />);
  expect(screen.getByText("暂无保存版本。")).toHaveFocus();
  expect(screen.getByRole("dialog", { name: "版本历史" })).toBeVisible();
});
