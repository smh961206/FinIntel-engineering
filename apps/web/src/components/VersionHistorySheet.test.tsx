import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useHistoryDiscard } from "../lib/useHistoryDiscard";
import { Dialog } from "./ui/dialog";
import { VersionHistorySheet } from "./VersionHistorySheet";

function History({ revisions, busy = false }: { revisions: number[]; busy?: boolean }) {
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
        pending={false}
        failed={false}
        busy={busy}
        retry={vi.fn()}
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

it("移除最后一项时让键盘用户留在版本历史", () => {
  const { rerender } = render(<History revisions={[1]} />);
  fireEvent.click(screen.getByRole("button", { name: "V1" }));
  rerender(<History revisions={[]} />);
  expect(screen.getByText("暂无保存版本。")).toHaveFocus();
  expect(screen.getByRole("dialog", { name: "版本历史" })).toBeVisible();
});
